# png-cellpose-seg-zip-canvas-krokicki-471

Reads a folder of **PNG images that differ in height and width** and the **Cellpose `_seg.npy` beside each
image**, members of one zip, as two arrays on the same planes: the images, and with `masks: true` the instance
ids each `_seg.npy` keeps under `masks`. One image is one z plane.

Why it exists: a `_seg.npy` is not an array file. Cellpose writes it with `np.save(name, {...})`, so it is a `.npy`
whose dtype is object and whose content, after the header, is a pickle stream of a dict. Loading it takes
`allow_pickle=True`, which runs whatever the stream names, and SPEC §5 forbids that; `image-npy-zip-member` and
`npy-planes-zip-glob-krokicki-179` therefore refuse the file. `cellpose-seg-npy-zip-member-krokicki-273` reads one
such file per array. This snippet reads a whole set from one url and one pattern, pairs each file with its image
by name, and puts images of differing size on one canvas, **without unpickling**.

**Both arrays add pixels the files do not hold.** An array has one shape, so every plane is a canvas. A file's
pixels sit unchanged in the centre of its plane and the rest of the plane is 0.

## What it reads

- **URLs.** Each url names one zip (a plain url; a zip inside another zip, `<outer zip>::<inner zip>`, is taken
  too). Several zips are concatenated in binding order. A url that names a member that is not a zip raises and
  says so: the pattern for the images is `params.images`, not a `::<glob>` part of the url. The zip is read by
  range through its directory (staged whole only where the server has no Range).
- **Planes.** The members `params.images` matches, sorted by member name as strings, that have a
  `<name without extension>_seg.npy` beside them (`a/103071_inverted.png` and `a/103071_inverted_seg.npy`): the
  name Cellpose saves an image's segmentation under. **An image without one is left out of both arrays**: it is
  an image nobody annotated, not an image without objects, and a background plane would say the second. A
  `_seg.npy` whose image the pattern does not match is not looked at. What macOS's Archive Utility adds to a zip
  (`__MACOSX/.../._<name>`, `.DS_Store`) is never a plane and is not listed in errors.
- **Raw form** (no `masks`). 8 or 16 bit grey PNGs as `zyx`, or RGB PNGs as `zcyx` with R, G, B as c; dtype
  `uint8` or `uint16`. All images of an array are of one bit depth and one of the two colour types. A palette
  PNG, one with alpha (stored, or a transparent colour), 1, 2 or 4 bit files and files that are not PNGs raise,
  named, with what they are.
- **Label form** (`masks: true`). The 2-D integer array under the key `masks` of each plane's `_seg.npy`: one id
  per object, 0 background, **as stored**; ids restart in every plane. Axes `zyx`. It must have exactly its
  image's height and width, else the file raises with both sizes. The dtype is that of the first plane's file
  (Cellpose writes `uint16`, or `uint32` for many objects); a file that keeps its ids in another integer type is
  a plane when all its values fit that dtype, and raises at read when one does not. Values are never changed.
- **Both.** `z` is there for one image too; it is a stack of independent images in name order, not depth.
  `access` is `plane`. Voxel size `None`: a PNG's pHYs is a print size, and a `_seg.npy` states no pixel size
  (`diameter` is an object diameter in pixels).

## How it reads without unpickling

A pickle stream is a program for a small stack machine. `_walk` runs that program with every opcode that would
import, call or set state replaced by one that only records it:

- a global (`GLOBAL`, `STACK_GLOBAL`) becomes a pair of names, never imported;
- a call (`REDUCE`, `NEWOBJ`, `NEWOBJ_EX`) becomes a record of what would have been called with which arguments,
  never made; `BUILD` keeps the state beside that record;
- a bytes value (`BINBYTES` and its kin) becomes its position and length, and is skipped;
- numbers, strings, `None`, tuples, lists, dicts and the memo work as in pickle. A dict is kept as its pairs, so
  no key is hashed.

In the result a numpy array is recognisable by shape alone: the call `numpy.core.multiarray._reconstruct`
(`numpy._core.multiarray._reconstruct` since numpy 2) with the state `(version, shape, dtype, Fortran order,
bytes)`, the dtype being the call `numpy.dtype('u2', ...)` with its byte order in its state. From the array under
`masks` the snippet takes shape, dtype, order and where the bytes lie, and checks that their length is height x
width x itemsize. The snippet imports neither `pickle` nor `pickletools`; the opcodes it knows are in
`snippet.py`, and any other is refused by name.

**The walk stops at the masks.** The Cellpose GUI saves `outlines`, `colors`, `masks`, then `flows` (several
float arrays, most of the file) and a few settings. As soon as the array under `masks` is complete, and the walk
stands among the items of the one dict `np.save` wrote, it ends: the rest of the member is neither fetched nor
inflated. The masks' bytes are then read by position (the member is inflated again up to their end). What
follows the masks is therefore not looked at, and the zip's CRC of such a member, which covers all of it, is not
checked. A file where the array is not met that way (`masks` missing or not 2-D integers, a dict of one key,
which pickle writes differently) is walked to its end, and then read or refused with the keys it holds.

## Params and how they are chosen

Nothing here needs `harness describe`; `harness list <zip url>` shows the member names, and the snippet's own
errors state the rest.

- **`images`** (needed by both forms): the fnmatch pattern of the images over the zip's member names, anchored
  at their folder, e.g. `traiining_GTG/*_inverted.png` (`*` also crosses `/`). Give a raw and its label the same
  urls and the same `images`: their planes are then the same files in the same order. Without it, or when it
  matches nothing, the error lists the zip's folders with the number of files, PNGs and `_seg.npy` files in each:

  ```
  params.images is required: the member name pattern of the images, such as 'train/*.png' (their _seg.npy files
  are found by name); https://ndownloader.figshare.com/files/60081614 has traiining_GTG/ (93 files: 47 .png, 46
  _seg.npy)
  ```

  A pattern that also matches `_seg.npy` files (`traiining_GTG/*`) raises and says to narrow it to the PNGs; one
  none of whose images has a `_seg.npy` raises with the name that was looked for.
- **`masks`**: `true` on the label; absent on the raw. A file without a usable `masks` raises with every key of
  its dict and what each holds (dtype and shape of an array), e.g.
  `no key 'masks' in the dict of this file ...; it holds: 'outlines' (uint16 array 709x644), 'colors' (uint8
  array 46x3), 'filename' (str), 'flows' (list of 4), ...`.
- **`canvas`** (optional): `[height, width]` of every plane. Left out, it is the smallest that holds every
  image: the largest height and the largest width among the planes' images, worked out from the PNG headers and
  so the same for a raw and its label. Give one only to pin the shape or to match a larger frame. A canvas
  smaller than an image fails at open, stating the images' heights and widths and the smallest canvas.
- **`count`** (optional): the number of planes, from a complete listing. Open fails on another number and then
  says how many files the pattern chooses and which of them have no `_seg.npy`, so the images that were left out
  are named there and a changed zip is noticed instead of shifting z.

## What the placement means

- An image of `h x w` occupies rows `(H - h) // 2` to `+ h` and columns `(W - w) // 2` to `+ w` of its `H x W`
  plane, and its masks the same pixels, so a label never lies on fill. The placement is this snippet's choice
  (as in the other canvas snippets here); the files state none, and none is needed, since image and masks share
  the image's own grid.
- The 0 around a smaller image is not data. It reads as background in the label and as black in the raw; an
  image may hold real 0 pixels too. Where the images' own background is bright, the fill makes an edge.

## What is checked when

- **At open**: each zip's directory; the PNG header (IHDR) of every plane's image, by range, so the sizes, bit
  depths and colour types of all images are known before any pixel is; and, in the label form, the first
  plane's `_seg.npy` up to its masks, which gives the dtype.
- **At read**, file by file: an image decodes to what its header says; a `_seg.npy` is a pickled dict with 2-D
  integer `masks` of its image's size, in a dtype whose values fit the array's. A region that lies wholly on the
  fill reads no file. The last file decoded is kept, so the patches of one plane cost one decoding.

## What is refused, with the reason in the message

- a `_seg.npy` that does not start with the `.npy` magic bytes, a `.npy` format version other than 1.0, 2.0 or
  3.0, a header that does not parse, a plain `.npy` array (not an object array);
- an object array that does not hold exactly one dict; a dict without `masks`; `masks` that are not a 2-D,
  non-empty integer array (the `(z, y, x)` masks of a 3-D Cellpose run are not split into planes here), or not
  of the image's height and width;
- a pickle stream of a protocol other than 3 or 4, the two `np.save` writes under Python 3; an opcode outside
  what `np.save` writes for a dict of arrays, lists, strings and numbers (persistent ids, extension codes,
  out-of-band buffers, the text opcodes of protocols 0 and 1), named with its position; a stream that is damaged
  or cut short before the masks are complete;
- images of two bit depths or colour types in one array, with the number of each and the first of each.

## Known limits

- The dtype is the first file's. A later file with ids that do not fit it (a `uint32` file with more than 65535
  objects after a `uint16` one) raises at read; the remedy is to leave its image out of `images`, in raw and
  label alike.
- A file's masks may be all 0 (an image saved without objects); the plane is then background.
- The ids are returned as stored. Whether they are consecutive is not looked at.
- Only `masks` is read; `outlines` (the same ids on the objects' outlines) and `flows` are not offered.
- Opening fetches every image's header: `io` reads in 1 MiB blocks, so for images scattered through a large zip
  that is about one block per image (52.9 MB for the example's 46 images, most of whose pixels lie in those
  blocks too).

## Example

`examples/figshare-30780305-metachrome-metaphase-chromosomes.yaml`: MetaChrome's training data, two zips at
Figshare. The fluorescence set (`training_fluo.zip`, TIFF images and TIFF masks) is read by
`image-tiles-glob-krokicki-9` as the issue's draft had it. The G-banding set (`traiining_GTG.zip`, 275.2 MB, all
members deflated) is read by this snippet: 47 inverted G-banded brightfield PNGs (8 bit grey, 548 to 1020 pixels
high and 551 to 1134 wide), 46 of them with a `_seg.npy` (7.1 to 21.7 MB unpacked each). `104343_inverted.png`
has none and is left out. The arrays are `zyx` (46, 1020, 1134), `uint8` and `uint16`.

What was looked at while the snippet was written:

- **Every `_seg.npy`.** All 46 are as the Cellpose GUI saves them (14 keys: `outlines`, `colors`, `masks`,
  `filename`, `flows`, `ismanual`, `manual_changes`, `model_path`, `flow_threshold`, `cellprob_threshold`,
  `normalize_params`, `restore`, `ratio`, `diameter`), pickle protocol 4 with numpy 2's module names. `masks` is
  `uint16`, C order, of exactly its PNG's height and width in every file, with ids 1 to n without gaps, n = 43
  to 49 per spread (a human metaphase has 46 chromosomes) and 2120 in all.
- **Every plane against a second reading.** Read by this snippet over range requests from the real url, all 46
  image planes equal the PNGs decoded from the extracted files, and all 46 label planes equal `masks` as numpy's
  own array reconstruction gives it (through an unpickler that resolves only numpy's array globals and refuses
  every other), each placed in the centre of a 1020x1134 plane of 0; whole planes and a stepped, reversed 256
  pixel region of each.
- **The masks on their images.** The mean image value inside the masks is above that outside in all 46 pairs
  (75 to 158 against 1 to 73; the images are inverted, chromosomes bright), and outlines of the masks drawn over
  the 22nd plane (`104291_inverted.png`, 656x975 in its 1020x1134 plane) follow the chromosomes.
- **Bytes.** From an empty cache, opening both arrays fetched 52.9 MB, a 256x256 label patch 3.1 MB, and
  reading every plane of both arrays 138.9 MB in all, half of the 275.2 MB zip: the flows are not fetched.
- **Harness.** `harness smoke` on the example binding: ok, no warnings, raw (26, 1024, 1024) and (46, 1020,
  1134), labels the same, 54.7 MB fetched. `harness crop --n 12` made 12 crops (3 fluorescence, 9 G-banding;
  one draw rejected for content, three for overlap, none for missing labels); `harness verify` found the PNGs,
  boxes and labels in order and one complaint per crop, `crop.json has no licence`, which is a field of the
  record, not of a reader.

The reading was also tested on files written for the purpose, through the loader and `io` over the harness's
range server: deflated and stored zips, pickle protocols 3 (numpy 1's names) and 4, whole arrays and regions
with steps, negative steps and single indices against numpy's own indexing; an explicit canvas and `count`; a
masks-only dict, big-endian, `int32` and Fortran-ordered masks, a `uint32` file after a `uint16` one (cast when
its ids fit, refused when not), all-zero masks; that of a 100 MB zip of stored members a label patch fetches
under 20 MB; a stream whose `__reduce__` names `os.system`, before the masks and after them, read without it
being imported or run; RGB images as `zcyx`; a zip inside a zip, stored and deflated; a server without Range;
and each refusal above. Those tests are not part of the
snippet directory. The example binding's `snippets_commit` is the commit before this snippet's own (a binding
can't name the commit that adds it); a binding written by the worker names a commit that contains the snippet.
