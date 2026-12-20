# tiff-shaped-deflate-npz-movie-i1417

Reads a movie that one file at an HTTP(S) URL holds whole, as **one array with a t axis (`tyx`), every frame in
it**, in the file's own dtype. Two kinds of file, told apart by their first bytes:

1. **a plain multi-page TIFF that tifffile wrote with a shaped description** (`{"shape": [300, 1024, 1024]}`)
   and **deflated** grey pages in strips, one page a frame, each page's IFD lying before its strips, between
   the pages;
2. **a NumPy `.npz` whose array holds every frame**, `[300, 1024, 1024]`, deflated (`np.savez_compressed`) or
   stored (`np.savez`).

It was written for BioStudies S-BIAD1135 (calcium waves in an MDCK monolayer expressing GCaMP6S, 300 frames of
1024x1024, a frame every 5 s): the raw `calcium_waves.tif` (478,305,956 B, uint16, ADOBE_DEFLATE, 32 strips of
32 rows a page) and the nuclei instance ids `segmentation.npz` (41,274,860 B, one array `a`, uint32, 1.26 GB
inflated). The record has time, and no catalog snippet presented either file with it:
`tiff-shaped-axes-i1043` reads one time point an array (`t`), `tiff-shaped-movie-i1219` reads uncompressed
pages only, `npz-image-zip-member-krokicki-120` reads one image of an `(n, y, x)` stack and
`npz-patch-volume-i878` one patch.

**`supersedes` is null.** The issue proposes that this snippet supersede `tiff-shaped-axes-i1043` and
`npz-image-zip-member-krokicki-120`. A superseded snippet is hidden from the match, and both read files this
one does not: the former zstd and LZW pages and pages of several samples, the latter `.npz` files inside a zip
and stacks of independent images, which are not frames. So they stay; a record with time takes this one.

## The order of the frames

**Frame i is what the file has at index i.** In the TIFF that is page i, the i-th IFD of the chain; in the
`.npz` index i along the array's first axis. The pages, and the planes of the array, count the axes before y
and x in the order of the stated shape, the last one fastest, which is how tifffile and NumPy write an array:
with `axes: tzcyx` page `(t * nz + z) * nc + c` holds `[t, z, c]`. Nothing is sorted and nothing is taken
from a name. Frame i of a label is frame i of its raw because both files are written from arrays of one shape
(the harness compares the shapes); for S-BIAD1135 `properties.csv` carries `label` and `frame` for the objects
of `segmentation.npz`, and frame 0's highest id and number of objects are in "Tested" below.

## What it does: the TIFF

**Open** costs one HEAD and the file's first 1 MiB block: the header, the first IFD and its description. The
lengths of the axes are the stated shape's; y, x and the dtype are page 0's. No other IFD is read.

**A page is found by walking the IFD chain.** A deflated page has no length that can be computed, each page's
IFD lies before its strips, and no IFD says which page it is: the only thing that numbers the pages is the
chain. So frame k is reached through the IFDs 1 to k, once for each opened array, as far as the furthest frame
asked for and no further. `io` reads in blocks of 1 MiB and the IFDs lie a page apart (1.59 MB here), so
**an IFD costs a block: reaching frame k for the first time costs about k MiB**, 300 MiB for the last frame
of this file, of 456. The file is never staged.

`ftp.ebi.ac.uk` takes 2 to 14 s to answer a request of any length, so 300 requests one after the other are
most of an hour. The blocks of the next 8 IFDs are therefore asked for at once (`io.read_many`, four requests in
flight), at the places that the distance between the last two IFDs predicts: the pages of a movie deflate to
nearly the same length (1,590,598 to 1,591,728 B over the first five here). The prediction only puts blocks
into `io`'s cache. The chain itself is then followed IFD by IFD from those blocks, so a prediction that
misses costs one more request (and a block that was not needed), never a wrong page.

**A read** takes the strips its rows lie in from the page's own IFD, in one request, and inflates them: 8 of
32 strips for a box of 256 rows here, 0.4 MB. Each page's IFD must describe a page like page 0. Strips stored
raw are read by the rows asked for. The horizontal predictor is undone for whole numbers.

`access` is `chunk` where a page has several strips or is stored raw, `plane` where a page is one deflated
strip.

## What it does: the `.npz`

An `.npz` is a zip with one `<key>.npy` member an array; an `.npy` is a text header (shape, dtype, order)
followed by the values in C order. The directory is read with `zipfile`, the header with `numpy.lib.format`;
nothing is unpickled.

**Open** costs the file's last block (the directory) and the block the array starts in, and inflates the
`.npy` header: 128 bytes. It checks that the member's length is what the header's shape and dtype take.

**A deflated array** is one deflate stream, which has no way to plane k but through what precedes it. A read
inflates the stream from the nearest place it has been before up to its plane and **keeps the state of the
inflation** (zlib's, with its 32 kB window: `decompressobj.copy()`) at the start of each plane it passes. Every
plane is so inflated at most once on the way, and a later read of any plane already passed inflates that plane
alone (4 MB here, under 0.1 s). What is fetched is the file up to the furthest frame read: frame k costs
k/300 of 41 MB here, once. The stream is asked for in stretches that double while a read goes on through it,
from one block to 8 MiB, so the whole file is 8 requests, and a read of frame 0 one block. The plane last
inflated is held, so the boxes of one plane cost one inflation. At most 512 states are kept (an array of more
planes keeps one every few planes).

**A stored array** (`np.savez`) is read by range: the rows a box covers, in one request.

`access` is `plane` for a deflated array (a box costs its plane, once the planes before it were passed) and
`chunk` for a stored one. A host that gives no size or ignores Range has its file staged whole (`io.fetch`),
TIFF or `.npz`, and `access` is then `file`.

`voxel_size_nm` is `None` for both: an `.npz` states none, and the TIFF's resolution tags (1/1, no unit, here)
describe print size. Take it from the record.

## Params

Neither needs `harness describe`: `harness smoke` on a binding that names the snippet prints the error, and the
error states what the file offers.

- **`axes`**: one letter of `tczyx` for each number of the shape the file states, each once, `y` and `x` last:
  `tyx` for a movie whose pages or planes are frames; `zyx`, `tzyx`, `tcyx`, `tzcyx` for other stacks. Neither
  file says which axis is time (tifffile calls it `Q`, an `.npy` header names nothing): that comes from the
  record (its `arrays[].axes`, `imaging.dimensionality`, the description of the acquisition), and the binding's
  `reasons` say so. Without it, or with a value that does not fit, open raises with the stated shape, what the
  file is and every value that fits:

  ```
  ValueError: https://…/calcium_waves.tif: params.axes is needed: the shaped description states shape [300, 1024, 1024] and names no axes; page 0 is 1024 x 1024 uint16, deflate, 32 strip(s) of 32 rows. It takes one letter of 'tczyx' for each of the 3 numbers, each once, with y and x last: 'tyx' or 'zyx' or 'cyx'. Which it is comes from the record: a file whose pages or planes are the frames of a movie is t
  ValueError: https://…/segmentation.npz: params.axes is needed: array 'a' has shape [300, 1024, 1024] and names no axes; array 'a' is uint32 [300, 1024, 1024]. It takes …
  ```

  A file that states `[y, x]` alone takes `yx` (the default) or leading axes of length 1 (`tyx`: a movie of one
  frame). `axes` may be left out where a TIFF's description names its axes itself (`"axes": "TYX"`).
- **`key`** (`.npz` only): the array's name as `numpy.load` names it (`a` is the member `a.npy`; `a.npy` is
  taken too). Not needed when the `.npz` holds one array, refused for a TIFF. Without it on a file of several,
  or with a name the file does not have, open raises and lists them: `params.key is needed, the name of the
  array to read, since the .npz holds several; arrays of the .npz (dtype, stored shape): a (uint32 [3, 512,
  512]), img (float32 [2, 512, 512])`. Which array is the image and which the label comes from the record.

## urls

One plain file url: one file is one array. A label is given the url of its own file.

## What it does not read

Each raises at open, or when the page is first needed, and says what the file or the page is:

- TIFF pages that are tiled, of several samples (RGB, channels in a page), compressed with anything but
  deflate (LZW, zstd, JPEG), of bits that are no whole bytes, with the floating-point predictor, or with an
  Orientation other than top-left; a page that is not like page 0;
- a TIFF without a shaped description (ImageJ, OME, Micro-Manager): the error quotes the description and the
  software tag; a stated shape that does not end in page 0's rows and columns, or has more than three numbers
  before them;
- a file with fewer pages than the stated shape's, when a frame that is not there is read, and strips or IFDs
  that lie outside the file (cut short);
- an `.npz` array that is of object, complex, string or structured dtype, in Fortran order, of fewer than 2 or
  more than 5 dimensions, in an `.npy` of a version other than 1.0 and 2.0, or whose member is not as long as
  its header says; a zip without `.npy` members; a bare `.npy`;
- zip members (`<zip>::<member>`), globs and several urls.

## Known limits

- **The first read of a far frame is slow and costs the way to it**: for the TIFF a block an IFD (frame 299
  of S-BIAD1135: 300 MiB and 8 to 12 minutes against EBI at the 1.6 to 2.4 s an IFD measured below, where the
  whole file is 456 MiB); for a deflated `.npz`
  the file up to that frame and its inflation. Both are paid once for each opened array, and `io`'s block
  cache holds the blocks for the job. A crop job that draws its frames at random pays for the furthest.
- **The pages are not counted.** Counting them is the whole walk, so the lengths of the axes are the stated
  shape's: a file with fewer pages raises when a frame that is not there is asked for, and pages behind the
  stated shape's (a second series that tifffile appended, with its own description) are never looked at.
- The prediction of where IFDs lie assumes pages of similar length. Where they differ much (a movie whose
  content changes abruptly) it misses, and each miss is a request for a block that was not needed: slower and
  costlier, never wrong.
- A zip's CRC is not checked for an array read in part, and TIFF strips carry none: `io` checks the length of
  every body. The snippet adds no retries to `io`'s own.
- The frames are in file order because the files say nothing else. A movie whose pages were written out of
  the order they were taken cannot be told from one that was not.
- No pyramid levels, no voxel size, big-endian values are byte-swapped to the native order unchanged.

## Example

`examples/s-biad1135-mdck-calcium-waves-timelapse.yaml`: the raw movie and its nuclei instance ids, both
`axes: tyx`. `annotations.npz` (80 x 1024 x 1024 int64 scribbles) is left out: nothing documents which raw
frames its 80 planes are, nor the classes of its values.

| | file | states | array | access |
|---|---|---|---|---|
| raw 0 | `calcium_waves.tif` (478,305,956 B) | `{"shape": [300, 1024, 1024]}` | tyx `[300, 1024, 1024]` uint16 | chunk |
| label | `segmentation.npz` (41,274,860 B) | `a`: `<u4 (300, 1024, 1024)` | tyx `[300, 1024, 1024]` uint32 | plane |

Tested against `ftp.ebi.ac.uk` when this was written (2026-12-18):

- `harness smoke` on the example binding, from an empty cache (13 s):

  ```
  {"ok": true, "shapes": {"raw": [[300, 1024, 1024]], "labels": [[300, 1024, 1024]]},
   "warnings": [], "errors": [], "bytes_fetched": 2477548}
  ```

  The first block of the TIFF, and the first block and the directory at the end of the `.npz`.
- Reads through the harness's `IO` and loader. The raw against tifffile's own decode of the same page
  (`TiffFile(io.open(url)).pages[t].asarray()`), the label against `zipfile`'s own inflation of `a.npy` from its
  start:

  | read | equal | cost | values |
  |---|---|---|---|
  | open raw | | 1,048,576 B, 0.9 s | tyx `[300, 1024, 1024]` uint16, `chunk` |
  | open label | | 1,428,972 B, 0.5 s | tyx `[300, 1024, 1024]` uint32, `plane` |
  | raw, a 256x256 box of frame 0 | yes | 0 B (the block of the open) | 13 to 4095 |
  | raw, the box of frame 1 | yes | 2 blocks, 6.5 s | 7 to 4095 |
  | raw, the box of frame 3, then the whole frame | yes | 3 blocks, 5.3 s | 0 to 4095 |
  | raw, the box of frame 40 (IFDs 4 to 40) | yes | 38 blocks, 64 s | 30 to 4095 |
  | label, frames 0 and 1 whole | yes | 0 B | ids 0 to 3996, 3996 objects, 65.5 % background; 0 to 4022 |
  | label, frame 150 whole | yes | 23,068,672 B, 22.5 s | ids 0 to 3998, 65.3 % background |
  | label, frame 40 whole, after 150 | yes | 0 B, under 0.1 s | ids 0 to 4016 |
  | label, frame 299 whole | yes | 16,777,216 B, 13.3 s | ids 0 to 3968, 65.5 % background |

  The label's reads fetched the file once in all (41.3 MB). The ids of a frame are 1 to its number of
  objects, as the record says of instance ids, and frame 299's are within the record's 0..4059.
- `harness crop --n 4` on the example binding, as the mia-data worker runs it: 4 crops made, none rejected,
  no errors or warnings, `source_access` `chunk`, **305,516,012 bytes in 10 min 23 s**. The crops are of
  frames 59, 247, 161 and 9, two placed on an annotation and two at random: the walk went to frame 247. The
  PNGs show the monolayer, and `harness preview` draws each label's outlines around the dark nuclei of the same
  frame (frame 247 looked at). `harness verify` finds every crop's files complete and reports one error a
  crop, `crop.json has no licence`: the Record block of the issue carries no licence, so the test record has
  none.
- On local files written by tifffile and NumPy, over the harness's range server, 28 tests through the loader
  and `io`: a deflated movie of 24 frames whose IFDs lie in different blocks (open costs one block and one GET;
  boxes, whole frames, single rows and columns, stepped and reversed selections, empty ones and negative
  indices, in an order that goes back and forth, all equal to the array written; a far frame costs no more
  than the blocks of the IFDs and its strips, with `read_many` and on a harness without it); one strip a page
  (`plane`), strips of 100 rows, raw strips of 7 rows and of the whole page, the horizontal predictor on
  uint16, int16 and big-endian, uint8, uint32, float32, float64, big-endian, BigTIFF, a user's description
  before tifffile's, a description that names its axes, `tzcyx` with pages counted in file order, one page as
  `yx` and `tyx`; `.npz` deflated and stored, each plane of a deflated array inflated once and a plane behind
  it for one inflation and no request, 1500 planes on 512 states, a stored array of 25 MB read for two blocks,
  `key` and `axes` with their errors, `tzyx`, bool, int64, big-endian uint32 and float64; a host without Range
  for both kinds (`file`); and `harness smoke` and `harness crop --n 4` of a raw/label pair. A missing or
  misfitting `axes` or `key`, tiles, RGB, LZW, zstd, an ImageJ file, a file cut short, a description that
  states more pages than the file has, a Fortran-ordered, object, complex or 1-D array, a zip without `.npy`
  and a file that is neither each raise as described above. Those tests are not part of the snippet directory.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
