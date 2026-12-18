# tiff-timelapse-stacks-http-glob-i938

Reads a folder of single-channel time-lapse TIFF stacks, one file per well or field, as one `zyx` array in which
**every frame of every file is a plane**, and the **partner file** of each (its mask stack, in another folder
under another extension) as a label array with the same planes.

```
training_data/FishDev_WT_01_1_MMStack_A2-Site_0.ome.tif                 Micro-Manager MMStack, 192 frames
                                                                        of 2054x2456 uint8, 973 MB
outputs/2020.07.30_FishDev_WT_01_1/segs/
  FishDev_WT_01_1_MMStack_A2-Site_0.ome_Probabilities.tiff_Binary.tiff  ImageJ stack, frames=192, palette
                                                                        pages storing 0 and 255, 969 MB
```

It was written for a deposit no catalog snippet read with its frames:

- the stacks are plain files in HTTP folders, about 1 GB each, and hundreds of them. `tiff-pages-partner-glob-i507`
  takes such a glob but reads one page of every file, 1 frame of 192;
- a Micro-Manager file is not one run of planes. Each frame has its own IFD, directly before its pixels, and its
  metadata (24 kB of JSON) behind them, so the IFDs lie 5 MB apart. A reader that follows the IFD chain to learn
  the frame count fetches a block of every frame, the whole file in the end. tifffile also reports the file as
  one of 96 positions with the others missing, and its OME-XML has no `Image`;
- a mask lies in another folder than its stack and has another extension, so no suffix names it;
- the stacks carry a resolution of 4294967295 pixels per cm, Micro-Manager's way of writing a pixel size of 0.

## How a file is read

A file is one of three kinds, tried in this order when its header is read:

1. **Micro-Manager** (bytes 8..15 hold the index map's marker and offset): the index map lists every image as
   channel, slice, frame, position and IFD offset. It is read whole in one request, and it lies in the first
   1 MiB block of the file together with the first IFD, so a file costs one block. Entries with offset 0 are
   frames the acquisition planned and did not write; they are left out. A file with more than one channel, z
   slice or position in its map is not read this way (kind 3 then says what its axes are). A frame's own IFD is
   read when a plane of it is first asked for, and must describe one uncompressed strip of the first frame's
   size and dtype.
2. **ImageJ stack**: the first IFD states `images=` and the planes follow it one after another, as ImageJ reads
   its own files. The IFDs at the end of the file are not asked for. `frames` and `slices` both above 1 is a
   hyperstack, read time point by time point with z fastest; `channels` above 1 is not read.
3. **Any other TIFF**, by its one tifffile series: YX pages along time or depth (`YX`, `TYX`, `ZYX`, `TZYX`, or
   pages the file does not name, `QYX`/`IYX`). This reads every IFD, which for a large remote file of many pages
   is most of the cost. Pages of uncompressed strips are read by range; compressed or tiled pages are decoded a
   page at a time. A channel axis, RGB samples or several series raise with the file's axes.

`read` fetches the rows a region covers, full width, and nothing else of the plane.

## Which headers are read at open

By default **only the first file's**. Every file is taken to have the first file's number of frames, which gives
the shape (files x frames) and each plane's file and frame; a file's own header is read when a plane of it is
first asked for and compared with the first file's. A file with another number of frames, page size or dtype
raises there, with its name and what it has, so nothing is ever read from a wrong place. This is the default
because a header is a 1 MiB block and two requests: an array of 95 stacks would spend 95 MiB and 190 requests
before its first pixel, in every job, and a host that drops requests (EBI drops about one in seven) ends such a
job more often than not. The first smoke of this snippet read all 563 headers of its binding and was ended by a
request that failed four times in a row, after 458 MB.

`frames_differ: true` reads every header at open, four at a time, and gives each file its own frames, so files of
different lengths make one array and the shape is exact from the start.

## urls

Each url is a plain file, a glob over an HTTP directory index `<dir url>/::<pattern>`, a zip member
`<zip url>::<member>` or a zip member glob (`fnmatch` syntax). A glob is expanded with `io.expand` and sorted by
name; several urls are concatenated in binding order; a file named twice raises.

**A label array is given the urls of its raw**, not those of the mask files, with `partner` (and the raw's
`exclude`). The snippet works out the raw's file list as it does for the raw and replaces each file by its
partner, so plane k of the label is a frame of the mask of the file that raw plane k is a frame of, whatever the
masks' names sort like. Mask files given as their own urls or glob are read too (no `partner`), in the order of
their own names.

## Params

| param | what it does | how it is chosen |
|---|---|---|
| `exclude` | File names, or `fnmatch` patterns over the file name alone, left out of the array. A name is what follows the last `/` of the url, before `partner` is applied (the raw's name, also in a label array). | From the folder listings (`harness list <dir url>/`): the stacks that have no mask in the mask folder, or that the binding gives to another array. `partner` raises with the names of the files whose partner is missing, and those are the names to exclude. An open over files of several page sizes or dtypes raises with each kind, its count and an example. An entry that matches no file raises with the names there are. |
| `frames_differ` | `true`: every file's header is read at open and each file has its own number of frames. | Absent unless the files differ. Where they do, a read says so: `<url>: 252 frames, the first file has 192 (...)`, and the binding then sets it (or excludes that file). It can be known beforehand from the files' sizes in the deposit's listing: stacks of one acquisition differ by a few kB of metadata, stacks of different lengths by whole planes. Set it in every array paired with this one too. It makes opening cost a block and two requests a file, so it suits arrays of few files. |
| `partner` | A list of `[text, replacement]` pairs. Each is applied in order to the url of every file (after `exclude`), and the file at the resulting url is read instead. | From the two folder listings: the pair that turns the stack's folder into the mask's, and the pair that turns the stack's extension into the mask's, e.g. `[["/test_data/run1/", "/outputs/run1/segs/"], [".ome.tif", ".ome_Probabilities.tiff_Binary.tiff"]]`. Each text must occur exactly once in every url: one that occurs 0 or several times raises with the url and the count. Every partner must be in the listing of its folder (or zip): if not, the error names the missing files and what the folder holds. |

None is required. `exclude` is given identically to an array and to every array paired with it.

## The array

- **Axes.** Always `zyx`. `z` runs over the files in order and, in a file, over its frames in file order: plane
  `k` is frame `k - (frames of the files before)` of its file. `z` is time within a file and a change of well
  between files, not depth: a crop is a plane. One file with one page is `(1, y, x)`.
- **One array is files of one page size and dtype**, and, without `frames_differ`, of one number of frames. A
  file that differs is named when its header is read: at open with `frames_differ` (all kinds at once, each with
  its count and an example), else when a plane of it is first read.
- **dtype and values.** The file's, unchanged (the array is in native byte order). A palette page is returned as
  its stored indices: the colormap is not applied, and a mask stored as 0/255 under an inverting colormap stays
  0/255 with 255 the foreground. A float file opens as float (a raw; the harness refuses a float label).
- **Voxel size.** From the first file, when its ImageJ description names a unit of length (`unit=` nm, um, µm,
  micron, mm, cm, m, inch): y and x from `YResolution`/`XResolution` as ImageJ reads them, pixels per that unit,
  or pixels per cm where `ResolutionUnit` is centimetre and the unit a micron (Micro-Manager's convention, which
  ImageJ converts). `None` when the numerator is 4294967295, which Micro-Manager writes for a pixel size of 0
  (no calibration set at the microscope), and for a TIFF without such a description, whose tags describe print
  size. The other files' pixel sizes are not read. No z size: z is time.
- **Access.** Of the files whose header was read at open. `chunk` when every plane is found by range (Micro-Manager, ImageJ stack, uncompressed strips),
  `plane` when some page must be decoded whole, `file` when a file had to be staged with `io.fetch` (a deflated
  zip member, a server that ignores Range).

## Cost

Opening reads one 1 MiB block (io's block size) of the first file, or with `frames_differ` of every file, plus
two more blocks of a first file that is Micro-Manager's, for its ImageJ description, which lies behind the first
frame. A 256x256 crop then costs its file's header block, if that file is not the first, the rows it covers (256
rows of 2456 bytes: one or two blocks) and, in a Micro-Manager file, the block that holds the frame's IFD, which
is usually the first of those. The smoke of the record's binding (6 raw arrays, 5 label arrays, 563 files)
fetched 32 MB.

## Tested on

`s-biad531-zebrafish-staging-timelapse-brightfield` (BioStudies S-BIAD531), over HTTPS from `ftp.ebi.ac.uk`:

- `training_data/FishDev_WT_01_1_MMStack_A2-Site_0.ome.tif` opens as `(192, 2054, 2456)` uint8, voxel size
  `None`. Frames 0 and 3 are equal, pixel for pixel, to the pages tifffile finds by following the IFD chain.
- Its mask, through `partner`, opens with the same shape. Frame 0 has 438,803 pixels of 255 and the rest 0: the
  area the deposit's results table gives for `unhatched:1`; frame 49 has 532,786, the table's area for slice 50.
  Frames 100 and 191 read as all 0; the table lists
  objects on 59 of this well's 192 frames, and those two are not among them.
- Raw array 2 of the binding (88 stacks) at plane 7690 is frame 10 of `..._D7-Site_0.ome.tif`, and the label
  array's plane 7690 is frame 10 of `..._D7-Site_0.ome_Probabilities.tiff_Binary.tiff`: 452,728 pixels of 255,
  under which the raw's mean is 14.9 against 42.9 outside (the embryo is dark on a bright field).
- The three A1 stacks with `frames_differ` open as 192 + 192 + 252 = 636 planes.
- The header of every raw stack of the deposit (288) was read once with `frames_differ`: see the binding's
  `reasons` for the counts. The masks' headers were not all read; their sizes are in the same place.
- `harness smoke` of the whole binding (6 raw arrays, 5 label arrays, 563 files): ok, see the pull request.

Offline, on files written for the test: Micro-Manager layouts of both byte orders with the index map out of
frame order and an unwritten entry, ImageJ stacks and hyperstacks, compressed and plain multi-page TIFFs,
regions with steps and negative steps against numpy, both ways of opening, and each error below.

## Limits

- Single-channel stacks only: no channel axis, no RGB. A Micro-Manager file that holds several channels, z
  slices or positions falls to tifffile's series and is refused where that has a channel axis.
- The frames of a file are planes, never a time axis of their own, and no param picks a time point or a step.
- BigTIFF Micro-Manager files and ImageJ stacks are read as kind 3 (every IFD).
- Without `frames_differ` a file that differs from the first is found when it is read, not at open: a smoke
  that touches one file does not prove the rest. Compare the files' sizes in the listing before binding.
- With `frames_differ` an array of hundreds of files costs a block and two requests for each before the first
  pixel, in every job.
- The pixel size is the first file's; the others are not compared with it.
- A partner is found by text replacement in the url. A deposit whose mask names are not a function of the
  stack's url needs the masks as their own urls, in an order that the binding's author has checked.
- A Micro-Manager frame whose IFD is not one uncompressed strip raises when it is read, not at open.

## Errors a binding author will meet

- `partner: N of M files named in <folder> are not there: ...; it holds ...`: the stacks without a mask; name
  them in `exclude`, in the raw and in the label.
- `partner: '<text>' occurs 0 times in <url>`: the text is not in that file's url; take it from the url shown.
- `<url>: 252 frames, the first file has 192 (...)`: set `frames_differ: true` in this array and in those paired
  with it, or `exclude` the file and bind it as its own array.
- `<url>: pages of 1024x1024 uint16, the first file's are of 2054x2456 uint8`, or `the N files are of 2 kinds: ...`: page size or dtype differs; `exclude` one kind and bind it as its own array.
- `exclude names no file of the N the urls stand for: ...`: the entry is not a file name; the error quotes some.
- `<url>: tifffile axes 'TCYX' ...`: the file has channels, which this snippet does not read.
- `<url>: the Micro-Manager index map names a frame at byte N, past the end of the file`: a truncated file.
