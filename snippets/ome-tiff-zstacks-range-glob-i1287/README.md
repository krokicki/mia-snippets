# ome-tiff-zstacks-range-glob-i1287

Reads a set of **independent z stacks that differ only in depth**, one TIFF per stack, as one array, by range:

- **multi-channel OME-TIFF z stacks** (one page per plane; channels, depth and plane order from the OME-XML) as
  `czyx`, and single-channel ones as `zyx`;
- **tifffile "shaped" stacks** (description `{"shape": [z, y, x]}`), the per-class integer masks of such images,
  as `zyx`.

It is for a folder of many large multi-channel images with a folder of masks per class under the same names: the
image folder and each mask folder, bound with the same `depths` (and `exclude`), are one layout, plane for plane.

- **URLs.** `<dir url>/::<glob>` over an HTTP directory index (`fnmatch` syntax), which stands for every matching
  file, or plain file urls; several urls follow each other in binding order. A file named twice raises.
- **Order.** The files of a glob are sorted by name **as text** (`io.expand`): `..._Z%2010_...` comes before
  `..._Z%201_...`. Folders with the same name stems have the same order, which is all the pairing needs.
- **Layout.** The stacks follow each other along z, each with its own planes, unchanged. File k is the z planes
  from `depths[0] + ... + depths[k-1]`, `depths[k]` of them. No voxel is added: height, width and channel count
  are the same in every file, and a file where they are not raises.
- **Axes.** `czyx` when the first file has more than one channel, else `zyx`.
- **dtype.** The first file's, or `dtype`. Values are the stored ones.
- **Voxel size.** OME `PhysicalSizeX/Y/Z` with their units (µm when none is named), in nm; an axis the file does
  not state is left out. A shaped stack states none (`None`). A file whose voxel size differs from the first
  file's by more than 0.1% raises.
- **Access.** `chunk`: a read costs the rows it asks for. `file` when the host serves the first file whole only.

## Params, and how each is chosen

None needs `harness describe`: open the array without them (`harness smoke`) and the error says what to give.

- **`depths: [35, 33, 24, ...]`**, the z planes of every file in url order. Several files without it raise
  `85 files (...) and params.depths is missing. By their headers the 85 files have 20 to 42 z planes, (channels,
  height, width) (8, 796, 796), dtype float32, voxel size nm {...}. ... czyx [8, 2761, 796, 796]. Give this
  array, and every array of the same names and depths that pairs with it, depths: [35, 33, ...]`. Copy the list.
  Every file is checked against its entry when it is read (the first at open) and a file of another depth raises,
  naming the file; a list of another length than the files raises at open. One file needs no `depths`.
- **`dtype: int32`**, where the files of one array differ in number type. The same error counts them (`The files
  are of several types (int32: 25, uint16: 60 files): give dtype: int32`) and names the smallest type that holds
  every value of each. Without it a file of another type than the first raises and names the dtype to give; with
  it a file that the type does not hold (no safe cast) raises.
- **`exclude: ['<name or fnmatch pattern>', ...]`**, files left out of what the urls stand for, spelt as the
  urls spell them (`%20` for a space). A file of 0 bytes holds no image; the same error names such files (`1 of
  them are empty (0 bytes on the host) ...: leave them out with exclude: [...]`), and a read of one raises the
  same advice. Leave out the files of the same image in every array that pairs with it (one pattern over the
  shared stem, `<stem>*`, does it for all of them), and bind that image by itself with the masks it has. A
  pattern that matches no file raises and quotes the names. `depths` then has one entry per file that is left.

## Files

Classic or BigTIFF, either byte order, grey pages (one sample) in strips, 8 to 64-bit integers or floats. The
structure is parsed here, by range, without tifffile:

- **Planes in one run** behind the first IFD (tifffile's contiguous series, shaped or OME): plane k is at the
  first strip + k × plane size. Taken when the first IFD's next-IFD pointer lies behind all the planes the
  description states and they lie inside the file. Open costs the first block of the file.
- **An IFD between the planes** (Huygens OME-TIFF: plane, IFD, plane, IFD, ..., a strip per row): the pages are
  a constant stride apart from the second on. The IFD of page k is read where the stride puts it and must be a
  page of this file (tags in rising order, the file's width, height, sample type and compression, strips in one
  run of the plane's bytes inside the file, and a next-IFD pointer unless it is the last page); the plane is read
  from the offsets that IFD states. Where no such IFD lies there, the chain is followed from the nearest page
  already known. The first use of a file costs three 1 MiB blocks (header, first IFD with the OME-XML, second
  IFD); a plane then costs its IFD and the rows asked for.
- **Deflated pages** (Compression 8 or 32946, predictor none or horizontal; tifffile writes mostly empty masks
  this way among raw ones in the same folder): the IFD chain is followed to the page, which in files that small
  is a few blocks, and the strips under the rows asked for are inflated.
- **OME-XML**: one Image, `SizeT` 1; plane order from `DimensionOrder` and the `TiffData` elements (`IFD`,
  `FirstC/Z/T`, `PlaneCount`; none: the planes in dimension order). The dtype is the page's, not `Pixels Type`.
- **Refused, with what the file is:** several images or time points, planes kept in another file (`UUID
  FileName`), colour or palette pages, tiles, other compressions, a description that is neither OME-XML nor a
  shaped grey stack (ImageJ and plain stacks: `tiff-zstacks-canvas-glob-i918`), strips that are not one run.
- A file the host states no length for is staged whole (`io.fetch`) and read from the copy.
- The planes of a box are asked for together (`io.read_many`, where the harness has it), as are the headers when
  files are measured. A request that fails in transit (a dropped or cut connection, a proxy's 502, a 5xx) is
  asked again after 2, 4, 8, 16 and 32 s.

## What the layout means, and known limits

- **z is not depth across files.** The last plane of a file and the first of the next belong to different
  images; a reader of the array as a volume cuts it at the running sums of `depths`. A plane crop never mixes
  files; a crop with a size along z can.
- **Pairing is by `depths`, `exclude` and the names.** Arrays given the same lists over folders with the same
  name stems hold file k at the same planes. Each array checks the depth of every file it reads; that the names
  correspond is checked by whoever writes the binding (`harness list`), not by the snippet.
- A wrong entry of `depths` is noticed only when its file is read, unless it is the first.
- The stride is a guess that is verified, not a walk: an IFD found there is taken as page k when it describes a
  page of this file. A file with two page layouts whose IFDs happen to fall on the stride would be misread;
  none was seen.
- Voxel size and channel count are the first file's; a file that differs raises when read, not at open (the
  measuring error lists such files).
- No time series, pyramid levels, multi-file OME sets or zip members. No fill: files of another height or width
  are another array.

## Example

`examples/s-biad3209-ineuron-multi-organelle-3d-masks.yaml`: BioStudies S-BIAD3209 on `ftp.ebi.ac.uk`, 85
Huygens-deconvolved OME-TIFF stacks (`Deconvolution/`, 8 channels, 796 × 796 float32, 20 to 42 planes, 406 to
853 MB each, 56.1 GB) and 850 mask stacks (`Segmentations/<stem>.ome-<class>.tiff`, 10 classes). What the files
turned out to be, all handled above: mask files of one class are uint16 in some images and int32 (or uint32) in
others; some cell masks are deflated; four mask files are 0 bytes on the host. The binding reads 81 images as
one raw, czyx [8, 2631, 796, 796], with ten label arrays of zyx [2631, 796, 796], and the four images with an
empty mask as four more raws with nine labels each.

Tested on the data: `depths`, `dtype` and `exclude` are what the snippet's error gave for the image glob and
each of the ten class globs (all 935 headers: 50 s and 176 MB for the 85 images, 10 to 60 s and 89 MB per
class); the class globs list the same 85 stems as the image glob and gave the same depths. Against tifffile's own
decode of the same files: four pages of two neighbouring images (20240201 TRC1 ctrl Z 3, 20 planes, and Z 2
before it, 31 planes) inside a read of 8 channels × 7 planes × 256 × 256 across their boundary (127 MB fetched,
of 1.0 GB in the two files), and whole ER and cell masks of two images (uint16 and int32 files read as int32;
a raw and a deflated uint32 file read as int64) were equal voxel for voxel. `harness smoke` on the example
binding passes (5 raws, 46 labels, 60 MB fetched, 36 s). The other layouts (BigTIFF, big-endian, tifffile
OME-TIFF, other dimension orders and TiffData, a stride that does not hold, predictors, strips of several
rows), the errors and the params were exercised on synthetic files over the harness's range server. The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
