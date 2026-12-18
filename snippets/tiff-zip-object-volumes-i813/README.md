# tiff-zip-object-volumes-i813

Reads the objects of one 3-D image that are stored as **one TIFF volume per object** among the members of a
zip, and merges them into one `zyx` array of instance ids.

Each member is a multi-page TIFF on the whole grid of the image, one page per z plane, 0 where its object is not
(`labels/Labels [1].tif`, `labels/Labels [2].tif`, ... beside the image `0.tif`, as napari saves one labels layer
per file). The array is 0 where no member is nonzero and elsewhere the id of the object there.

It exists because no other snippet does this: `tiff-zip-staged-instance-masks` merges one-object masks of a zip,
but 2-D planes only; `tiff-targz-object-masks-krokicki-80` merges 3-D object masks, but from a tar.gz; the
single-member TIFF snippets read one object's file.

## URL and params

- **URL.** Exactly one: the zip itself, without `::`. The members are chosen by `members`, not by a glob url
  `<zip>::<glob>`, because of what each costs. With the zip's url the snippet reads the zip by range through
  `io.open`, in `io`'s 1 MiB blocks: the directory and all the members that lie in one block are one request.
  A glob url is fetched one member a request, and the tested host limits requests: of the 95 members, 44 came in
  12 minutes, the other requests being answered 429. A `harness fetch` of the binding caches the zip whole, and
  the snippet then reads it from the cache (checked: after it, smoke with no host allowed passed with 0 bytes
  fetched). A url with `::` raises and says so.
- **`members`** (needed): an `fnmatch` pattern over the zip's member names (`*`, `?`, `[..]`; `*` also crosses
  `/`) that fits the object volumes of one image and nothing else, e.g. `labels/Labels*.tif`. A pattern that is
  a member's exact name is that member, so a name with `[` in it (`labels/Labels [1].tif`) can be given as it
  is. **How to choose it:** leave it out. Open then raises with the zip's folders, each with its number of files
  by extension and its first and last file, e.g. `labels/ (95 .tif: 'labels/Labels [1].tif' to
  'labels/Labels[97].tif'); (top level) (1 .tif: '0.tif')`. `harness list <zip url>` prints the same names. A
  pattern that matches nothing raises with the same list. Nothing else has to be known about the files.

The pattern must not select the image the objects were drawn on: a member whose shape or type differs from the
first raises, naming it.

## What the array is

- **Order.** The members are sorted by name with white space ignored and each run of digits read as a number:
  `Labels [9].tif`, `Labels [10].tif`, ..., `Labels [71].tif`, `Labels[72].tif` (the tested zip writes the
  names both ways).
- **Objects and ids.** An object is one nonzero value of one member. A member that holds two values is two
  objects, and an all-zero member is none. The id is **the value the member stores**, when no member before it
  in the order holds that value. A value that an earlier member holds already is another object there: it gets
  a new id, counted on from the largest value any member stores, in the order of the members and then of the
  values. So ids are the files' own wherever the files' ids are unique, and two objects never share one.
  Binary masks (every member 0 and one same value, say 255) come out as 255 for the first member and 256,
  257, ... for the following ones.
- **Overlap.** A voxel that is nonzero in several members takes the id of the last of them in the order. The
  files do not say which object is in front, so the rule is a fixed convention (it decides 2 voxels of the
  tested dataset).
- **Axes and shape.** `zyx`, the shape of the first member. Every member must be a TIFF of one series whose
  pages are its z planes: tifffile axes `ZYX`, or `QYX` / `IYX` where the file does not name its page axis (a
  plain multi-page TIFF, or one tifffile wrote with only a shape). That the pages are z is the binding's to
  say, from the record. Size-1 axes are dropped. A single plane, pages with samples (RGB), channels, time
  points and a stack stored behind one page are refused.
- **dtype.** The members' integer type when it is 32 or 64 bits wide (int32 for the tested files), else int32
  (for bool, 8 and 16 bit members), so that new ids fit. Float members are refused; negative values are
  refused when read.
- **Voxel size.** `None`. The tested members state none (`XResolution` = `YResolution` = 1/1 with
  `ResolutionUnit` none), and the snippet reads none from other files either: the grid is the image's, and the
  raw's snippet reports its size.
- **Access.** `file`. `open_array` reads the zip's directory and the first member's TIFF header (the member is
  inflated whole for it, a zip member cannot be read in part; no page is decoded). The first `read` reads and
  decodes every member, one page at a time, because which values the members share, and so every object's id,
  is known only then. It keeps, per z plane, the bounding box of each member's nonzero part, not the volume:
  95 members of 63 x 256 x 256 take 2.7 s and 1.8 MB of boxes. Later reads decode nothing and are put together from
  the boxes that meet the region asked for, whatever its z, y and x (ints, slices, steps).

## Tested on

`examples/zenodo-7692392-3dl-nucount-3d-nuclei-labels.yaml`: the 3DL_Nucount deposit, one deflated zip of
3,654,268 bytes with the image `0.tif` (63 x 256 x 256 uint8, bound with `tiff-zip-member-dtype-i351`) and 95
object volumes `labels/Labels [N].tif` (N = 1 to 71) and `labels/Labels[N].tif` (N = 72 to 97; 24 and 29 are
absent), each 63 deflate pages of 256 x 256 int32 written by tifffile (axes `QYX`).

Smoke passed with shapes `[63, 256, 256]` for both, no warnings, 3,677,002 bytes in 3 answered requests (a
HEAD, the member `0.tif`, and the zip's last block, which holds the directory and all 95 label members: 508,540
bytes).
Measured on all 95 members, and the snippet's output compared voxel for voxel with a merge made without it:

- Not every file is one object with its own id, as the record's two sampled files suggested. 92 members hold one
  value, N + 1 for `Labels [N]`, except `Labels [32]`, which holds 1; `Labels [10]` is all zeros; `Labels [71]` holds 11
  (5,345 voxels, z 10 to 14) and 72 (1,639 voxels, z 23 to 26), and `Labels[72]` holds 1 (10,274 voxels, z 0 to
  10) and 73 (4,475 voxels, z 36 to 44): in both files two nuclei far apart. The value 1 of `Labels[72]` and
  the value 1 of `Labels [32]` (2,039 voxels, z 18 to 23, elsewhere in the image) are two nuclei as well.
- So the array has 96 objects: the stored ids 1 and 2 to 98 without 25, 30 and 33, and the id 99 for the object
  that `Labels[72]` stores as 1. Numbering the members instead would have merged two pairs of nuclei, and
  keeping every stored value would have given two nuclei the id 1.
- Two voxels are set in two members (`Labels [22]` and `Labels [28]`, at z 21); they take the later one's id.
- The objects lie on the image as stored: mean of `0.tif` inside the objects 124.9, outside 44.2 (56.1 against
  50.0 with z reversed, 71.8 and 69.6 with y or x flipped). 7.8 % of the voxels are labelled. On the planes
  `harness describe --binding` measures, every id is one connected component.

`harness crop --n 4` made 4 crops with labels, and their overlays outline the bright nuclei.

## Known limits

- The first read costs every member, whatever the region: time and bytes grow with the number of objects times
  the number of planes. The ids cannot be given before that (see above), so there is no cheaper unit.
- Memory: the bounding boxes of all objects on all planes, in the array's dtype (close to nothing for small
  objects; an "object" that fills its volume costs the volume), and one decoded page while a member is read.
- One zip, one image: the pattern selects the objects of one grid. Several images in one zip are several label
  entries, each with its own pattern.
- Overlapping objects cannot both be kept in one array.
- Only what tifffile and imagecodecs decode, in zip members that Python's `zipfile` inflates (stored, deflate,
  bzip2, lzma; not deflate64). A member's CRC is checked by `zipfile` when it is read.
- The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
  commit that adds it); a binding written by the worker names a commit that contains the snippet.
