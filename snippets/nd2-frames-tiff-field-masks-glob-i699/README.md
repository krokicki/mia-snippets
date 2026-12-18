# nd2-frames-tiff-field-masks-glob-i699

Reads a folder of multi-frame Nikon ND2 files (NIS-Elements) as one array: every frame of every file is one z
plane and the components are c (`zcyx`), the files in name order and the frames of a file in file order. It
also reads the masks of those frames, one single-page YX TIFF per frame in a subfolder per ND2 file, stacked in
the same order (`zyx`): plane (file, frame k) is the mask numbered k+1 of that file.

```
<folder>/0X.nd2                 6 frames x 3 components      raw planes 0..5
<folder>/0X/0X-001-Mask.tif     the mask of frame 0          label plane 0
<folder>/0X/0X-006-Mask.tif     the mask of frame 5          label plane 5
<folder>/1X.nd2                 6 frames                     raw planes 6..11
...
```

Both arrays of a pair have the same url, the ND2 files' glob; the label array adds `read: masks`. The `nd2`
package is not on the harness allowlist, so `snippet.py` parses the ND2 container itself with `struct` and
numpy; TIFFs are parsed by tifffile.

- **URLs.** Each url is a glob over an HTTP directory index, `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[0-5]`), expanded with `io.expand` and sorted by name, or the plain url of one ND2 file. Names are
  matched as the index writes them (percent-encoded). Several urls follow each other in the order given, so an
  array may span several folders; masks are looked for below each file's own folder. Zip members are refused.
- **Planes.** z is a count of frames across the files, not a depth: file 0's frames 0..n0-1, then file 1's.
  The frame count of a file is its `uiSequenceCount`; the snippet does not interpret a file's T, Z or XY
  loops, so a binding says what a frame is (here the record: the only loop is the position loop, so frame k is
  field k+1). An array always has a z axis.
- **ND2 container.** A run of chunks: a 16-byte little-endian header (magic `0x0ABECEDA`, name length, data
  length), a NUL-padded name ending in `!`, then the data. The file's last 40 bytes are
  `ND2 CHUNK MAP SIGNATURE 0000001!` and the offset of the chunk map, which lists every chunk's name and
  offset. Each chunk the snippet uses is checked at its offset (magic, name, length within the file).
  `ImageAttributesLV!` and `ImageCalibrationLV|0!` are in Nikon's binary "lite variant" encoding (typed, named
  entries, nested levels), decoded here. A file is taken as ND2 by that signature at its end and by an
  `ImageAttributesLV!` chunk in the map; the first chunk (`ND2 FILE SIGNATURE CHUNK NAME01!`, `Ver3.0`) is not
  read, which saves one 1 MiB block per file at open.
- **ND2 shape and dtype.** From `SLxImageAttributes`: `uiSequenceCount` frames, `uiComp` components,
  `uiHeight`, `uiWidth`, `uiBpcInMemory` 8 or 16 as uint8 or uint16; the array is `(frames of all files, uiComp,
  uiHeight, uiWidth)`, also for one component. Components are in file order: the channels as NIS-Elements
  lists them. Channel names are in `ImageMetadataSeqLV|0!` and are not read (an `Array` has nowhere to state
  them); a binding takes them from the record. All files of one array must have the same components, size and
  type: `open_array` reads every file's attributes and raises with the files of each kind.
- **ND2 pixels.** `ImageDataSeq|k!` holds an 8-byte time stamp and then `uiHeight` rows of `uiWidthBytes`
  bytes of frame k, top row first, components interleaved per pixel (y, x, c), little-endian; row padding beyond
  `uiWidth * uiComp * bytes` is dropped. Values are the stored numbers, nothing is scaled. A file whose chunk
  map lacks one of its `uiSequenceCount` frames (an acquisition stopped early) is refused with the missing
  frame numbers.
- **Masks.** Found through `masks`, see **Params**. One series of axes `YX` (one page, no sample axis) of an
  integer or boolean type, returned as stored. An uncompressed page whose strips follow each other is read by
  row range; any other page (PackBits as here, other compressions, tiled, strips apart) is decoded whole by
  tifffile when a plane of it is read. The first mask gives the array's size and type and must have the y and x
  size of the ND2 frames; a later mask that differs raises when its plane is read.
- **Voxel size.** `y` and `x` in nm from `SLxCalibration.dCalibration` (um per pixel) of the first file's
  `ImageCalibrationLV|0!`; `None` when the chunk is missing, `bValid` is false, the value is not a positive
  finite number, or `dAspect` is not 1. Every further ND2 file must state the same (to 1e-6), which is checked
  when a plane of it is first read (the chunk lies in the middle of these files, a block of its own). There is
  never a `z` size. A masks array reports `None`: a mask is on the grid of the frame it labels.
- **Access.** `plane`: a plane is a frame with a chunk header of its own, or a TIFF file of its own (a HEAD,
  the page, here decoded whole), so the harness draws its crops plane by plane. `read` still asks for no more
  than the rows of its region: one byte range of `rows * uiWidthBytes` bytes of the frame (all components and
  the full width, since they are interleaved); `c` and `x` are cut locally. A file `io.open` refuses with
  `NeedsFetch` (a server without Range or Content-Length) is staged whole with `io.fetch`.
- **What `open_array` reads.** The directory index of each url; of every ND2 file the last 1 MiB block (chunk
  map and attributes; one HEAD and one GET per file); of the first file its calibration. With `masks`, the
  index of each file's mask folder, and for a masks array the first mask. No pixels. A smoke of one
  folder of 8 files here (both arrays opened, one 256 x 256 patch of each read) fetched 9.3 MB.
- **A transfer that fails.** Opening one folder is some four requests per ND2 file (the file's HEAD and last
  block, its mask folder's HEAD and index), about a hundred for the example's three folders before the first
  pixel. The harness asks four times, 1, 4 and 16 s apart, for a request that fails. When a
  step (a listing, opening an ND2 file, reading a plane's rows or its mask) still fails **in transit** after
  that, the snippet makes it again after 2 s, then 10, 30 and 60 s, and raises the fifth failure. In transit
  means the HTTP client's transport errors (a proxy's `502 Bad Gateway` for the tunnel, a connection refused,
  dropped or cut, a timeout) and a 5xx answer, told by class name since a snippet may not import the client.
  A 4xx, the byte cap, a host that is not allowed and every error about a file's content are raised at once.
  What the harness cached of the step (listings, validators, 1 MiB blocks) is not asked for again, and bytes of
  a failed body are not counted by the harness. The retry of a transfer is the harness's (SPEC §0); it is
  repeated here because the crop job of this dataset ended on a request that failed four times in 21 s, see
  **Tested on**, and a snippet PR may not change the harness.

## Params

- `read` (str, optional): `images` (default) for the frames, `masks` for their masks. A label array sets
  `masks` and keeps the raw's urls: which frame a mask belongs to follows from the ND2 files' frame counts,
  and one glob over a folder's index does not reach the per-file subfolders.
- `masks` (str): the name of a frame's mask relative to the folder of its ND2 file, as a template.
  `{name}` is the ND2 file's name without its extension; `{field}` is the frame's number from 1, in digits with
  any zero padding (`1`, `001`); `*` stands for any text. `{field}` occurs once, in the file's name; `*` only
  in the file's name and not next to `{field}`. E.g. `{name}/{name}-{field}-Mask.tif`, or
  `{name}/*-{field}-Mask.tif` where a mask's name does not begin with its ND2 file's (`HG.nd2` with
  `HG/HG105-001-Mask.tif`). A template without a folder (`{name}_{field}.tif`) names masks beside the ND2
  files. Other files of a mask folder (`Thumbs.db`) are ignored; two files that are the mask of one field raise.

  Required with `read: masks`. Give it on the raw array as well: both arrays then make the same check and keep
  the same planes. Without it an images array takes every frame.

  It is chosen from the record's `alignment_notes` and from the folder's listing (`harness list <dir url>/`).
  The snippet says what is there when it does not fit: a `read: masks` array without `masks` raises with what
  the ND2 folder holds (files by extension, subfolders) and what the subfolder named after its first file
  holds; a file whose folder has no file of the template's form is reported with what that folder holds.
- `names` (dict, optional): for an ND2 file whose masks do not use its name, the name they use: what `{name}`
  is for that file. `{HG105: HG}` reads the masks of `HG105.nd2` from `HG/HG-001-Mask.tif`. Keys are ND2 names
  without extension and must be files of the array (the error lists them); two files of one folder may not get
  the same name. It is chosen from the error for a file without a mask folder, which names the subfolders that
  no ND2 file is named after, and it is a claim the binding must support (equal frame and mask counts, and a
  look at the pixels), since nothing in the files states it. Needs `masks`; the same on both arrays.
- `unpaired` (str, optional): what happens where a file's frames and its mask numbers differ, i.e. the mask
  numbers are not exactly 1..`uiSequenceCount`. `raise` (default) refuses the array with every file's frame
  count and mask numbers (`0X.nd2: 6 frames, masks of fields 1-6; 1X.nd2: 8 frames, masks of fields 1-7; c.nd2:
  4 frames, no folder 'c/'`) and the number of planes `drop` would leave. `drop` leaves out a frame without a
  mask and a mask without a frame, and a file without a mask folder entirely; the planes that remain keep their
  order. Give the same on both arrays; they then hold the same planes. Needs `masks`.
- `planes` (int, optional): the z length the binding expects. When the array has another, the error gives
  every file's frame count (with `masks`, its mask numbers too), so `planes: 0` shows them. With it a folder
  whose files or frames changed since the binding was written fails at open instead of shifting z.

The z length of an array is the sum of its files' frame counts, less what `drop` leaves out; `harness smoke`
reports it as the shape.

## Known limits

- A file's loops are not interpreted: every frame is a plane. A file with a time or z loop besides its
  positions has more frames than fields, and its masks then differ in count, which raises.
- Only uncompressed ND2 frames (`eCompression` 2), unsigned 8- and 16-bit (`ePixelType` 1), in the `Ver3.0`
  chunk container with lite variant metadata. Lossless and lossy ND2, float ND2, the XML-based and the
  JPEG2000-based older ND2 and a file without its chunk map are refused, each with the value that does not fit.
- `uiBpcSignificant` (e.g. 12 significant bits in a 16-bit sample) is not applied.
- Every ND2 file of an array is opened by `open_array` (its frame count is needed for the z length): one HEAD
  and one 1 MiB block per file, for the raw and (from the cache) for its label. A binding of many folders pays
  that for each before the first crop.
- The pixel size of a file other than the first, and the size and type of a mask other than the first, are
  checked only when a plane of it is read.
- The planes of an array are what the listings and the files hold when the job runs; `planes` pins the count,
  not the names.
- A PackBits (or otherwise compressed or tiled) mask is decoded whole for every read of its plane.
- RGB, multi-page, multi-series and float TIFFs are refused as masks.
- HTTP directory indexes only; no zip members.
- Tested on real data with 3-component uint16 ND2 files of 6 and 9 frames without row padding and PackBits
  uint8 masks (the example binding). Row padding, uint8, one component, a missing or invalid calibration, files
  that differ, the refusals, `unpaired: drop`, masks beside the files, uncompressed masks by row range, several
  folders in one array and a server without Range were exercised on synthetic files only.

## Tested on

`idr0095-ecoli-autoregulation-phase-fluorescence` (IDR idr0095, `ftp.ebi.ac.uk`): E. coli on agarose pads,
phase, YFP and Tx Red (mCherry) per field, with one Schnitzcells instance mask per field. The index lists 412
ND2 files in 54 folders below `20200831-ftp/` and 3,221 `*-Mask.tif` files, the record's field count; 4 to 16
masks per file. The example binds three of the folders, one for each way the masks are named:

| folder | files | planes | what it needs |
| --- | --- | --- | --- |
| `AO1TO1-Trial1/` | 8 x 6 frames | 48 | `*` in `masks`: `HG.nd2` has `HG/HG105-00N-Mask.tif` (also in `AO1TO2-Trial1/`, `AO1TOid-Trial1/`) |
| `AO1TOid-Trial2/` | 8 x 9 frames, `5X.nd2` 6 | 78 | `names: {HG105: HG}`: `HG105.nd2` with the folder `HG/` |
| `DAStag_Trial2/` | 8 x 6 frames | 48 | `names: {DAS: B, DASnoO1V1: no}` |

By the listing, the folders that need `names` besides these are `Notag_Trial2/` and `Notag_Trial3/`
(`ATnoO1V1.nd2`, with a folder `no/` that no ND2 file is named after); that pairing was not read. Every other
ND2 file has a folder of its own name whose masks begin with it. Frame counts are known only for the three
folders bound.

Checked on those folders: planes 0, 5, 38 and 47 of the first are equal in every pixel to `nd2-http`'s reading
of frames 0 and 5 of `0X.nd2`, frame 2 of `HG.nd2` and frame 5 of `no.nd2`, and their masks to tifffile's
decoding of `0X-001`, `0X-006`, `HG105-003` and `no-006`; a 256 x 256 patch read by row range equals the same
box of the whole plane. Field 1 of `0X.nd2` has the record's per-channel ranges (2851-7552, 51-6300, 107-6493)
and 113 mask ids. The phase channel is darker inside each mask than outside (3814 against 5206 on field 1 of
`0X`) and not under the mask rotated or transposed (5178, 5187). The three `names` pairings show the same
difference, and the crossed pairs `DAS` with `no/` and `DASnoO1V1` with `B/` do not (the binding's reasons give
the numbers).

The transfers (second round). The first crop job on this binding ended in `ProxyError: 502 Bad Gateway` after
8.0 MB, inside `open_array`. It is the link and not the files: from the job's sandbox the proxy answered the
`CONNECT` to `ftp.ebi.ac.uk:443` with `502 Bad Gateway` at once (0.09 s) for 22 of 60 and 41 of 150 one-request
probes, up to five in a row and for 2 s at most; the others were served. The harness's transfer log of three
jobs counts 97 of 367 attempts as dropped. A request therefore fails all four of the harness's attempts about
once in a hundred, and a job that makes more than a hundred does not get through: `harness smoke` of the example
with the snippet as it was ended in the same error after 4.0 MB. With the step made again by the snippet
(**A transfer that fails**):

- `harness smoke` of the example: ok, the six shapes above, no warnings, 20.2 MB; 158 attempts, 43 failed, one
  request failed for the harness (four attempts) and was read at the snippet's second try.
- `harness crop --n 8`: 8 crops from raws 0 and 1, no errors, 68.7 MB; 177 attempts, 46 failed, one request
  failed for the harness and was read at the snippet's second try. `harness verify` finds only `crop.json has no
  licence` on each (the issue's record block carries no `license`). The four crops that hold cells have mask
  ids on the bright cells of their channel (stretched values 23054 to 53957 inside the masks against 13590 to
  16359 outside); the other four lie on empty background and have empty masks.
- `_transient` on the client's own classes: `ProxyError`, `ConnectError`, `ReadTimeout`, `RemoteProtocolError`,
  `ReadError` and `HTTPStatusError` of 500, 502 and 503 are made again; `HTTPStatusError` of 403, 404 and 429,
  `BudgetExceeded`, `HostNotAllowed`, `NeedsFetch`, `ValueError`, `OSError`, `KeyError` and `IndexError` are
  not. `_again` returns after 0, 3 and 4 failures (waits 2, 10, 30, 60 s), raises the fifth, and raises a
  `ValueError` at once.

What makes the proxy refuse a tunnel was not found, and whether the worker's job sees the same rate is not
known. A link that fails more often than this, or for minutes, still ends the job.
