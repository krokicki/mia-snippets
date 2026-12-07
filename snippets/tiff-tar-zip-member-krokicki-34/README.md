# tiff-tar-zip-member-krokicki-34

Reads one TIFF (multi-page or single page) with `tifffile` when the TIFF is a member of a zip and that zip is
itself a member of a plain, uncompressed tar. Exactly one URL per array, the tar's own plain URL; the zip and the
TIFF are named by params. Optionally the array is only a box of the file (`z_first`/`z_last`, `y_first`/`y_last`,
`x_first`/`x_last`, as in `tiff-zip-member-box-i90`), and only every `z_step`-th plane of it.

Why it exists: `pnnl-33649-trailmap-noradrenergic-axons` is one 746 MB tar whose training data are the 18 TIFFs
of `data.zip`, a member of that tar. The harness reads zip members (`<zip url>::<member>`), but read as a zip the
tar shows the directory of the last thing in it, an `.xlsm` spreadsheet, and the tar.gz snippets inflate a gzip
stream that is not there.

## How the file is reached

Nothing is fetched whole. All bytes come from `io.open(<tar url>)`, range reads cached in 1 MiB blocks.

1. **The tar's headers** are walked from the first to the last with `tarfile` (512 bytes each; pax headers, GNU
   long names and macOS `._*` entries are entries like any other). A member's data is skipped, so the walk costs
   the block each header lies in: 6.1 MB for the example's 19 entries.
2. **The zip's directory** is read from the end of the zip's byte range inside the tar, with `zipfile`.
3. **The TIFF** is read from its own byte range inside the zip:
   - a *stored* member by range, page by page (`access: plane`): the TIFF header, the IFDs tifffile needs and
     the pages a read asks for;
   - a *deflated* member (`access: file`) is inflated from its start as far as the reads have reached, and what
     was inflated is kept in memory. A deflate stream has no index, so byte n costs every packed byte before it;
     bytes behind the furthest read are never asked for. The member's length and CRC, as the zip's directory
     states them, are checked when its last byte is reached. tifffile looks at the second IFD of an ImageJ stack,
     which lies behind the pixels, and at every IFD of any other multi-page TIFF, so such a member is inflated
     whole when it is opened (the example's raw: 9.4 MB packed, 13.3 MB inflated); a single-page member is
     opened from its first bytes.
4. On a server without Range (`NeedsFetch`) the tar is staged whole with `io.fetch` and read in place.

Of a page stored as it is (uncompressed whole-byte samples, one per pixel, strips in order with no gap) only the
rows a read covers are read, and the columns are cut from them. A stack whose planes lie in the file one after
another, as ImageJ writes it, is read by each plane's place in the file. Any other page (LZW, deflate, tiled,
RGB) is decoded whole by tifffile and then cut. The values are the same either way.

- **Axes.** tifffile's `series[0].axes`, mapped to `czyx`: `Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`, `X`. Size-1
  axes other than y/x are dropped; the native order is kept (an RGB `YXS` file is `yxc`). Any other axis (`T`,
  …) or two letters mapping to one axis fails with a message asking for `params.axes`.
- **Dtype.** The file's, in native byte order (ImageJ writes big-endian).
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` (with units), or ImageJ `unit` + `X/YResolution` + `spacing`;
  otherwise `None`. With `z_step` the z size is the file's times the step, the distance between the planes the
  array keeps. A y/x box does not change it.

## Params

No param needs `harness describe`: a param that is left out or does not fit fails at open with the choices.

- `zip` (needed): the zip's name in the tar as the tar spells it, or the end of that name after a `/` when only
  one member ends so (`data.zip` for `35673_….tar/data.zip`). Left out or not found, the error lists the tar's
  members ending in `.zip` (all its files when there is none); a name that several members end with lists
  those. A regular file under that name that is not a zip fails as "not a zip file".
- `member` (needed): the TIFF's full name in the zip. Left out or not found, the error lists the zip's `.tif` /
  `.tiff` members, sorted (the first 40 and the count; `__MACOSX/` entries left out).
- `axes` (optional): one `czyx` letter per axis of tifffile's series after the size-1 non-y/x axes are dropped.
  Only when the file's own axes are wrong, with the reason in the binding.
- `z_first`, `z_last`, `y_first`, `y_last`, `x_first`, `x_last` (optional): the box of file indices (0-based,
  both ends included) that forms the array; an end left out is the file's own. Fail at open unless
  `0 <= first <= last < size`, or when a z param is set on a file with no z axis.
- `z_step` (optional, default 1): the array's plane i is the file's plane `z_first + i * z_step`, up to
  `z_last`. For a label that is annotated on every n-th plane only.

The box is a fixed part of the file that the binding declares; the snippet does not sample or choose, and the
harness draws every crop inside the array it is given. The harness compares the shapes of a raw and its label,
not their offsets: **the binding is responsible for boxes that name the same voxels**, and its `reasons` say
where the numbers come from. A crop's `plane.z` and `box.y`/`box.x` in `crop.json` count in the array: file
plane = `z_first + z * z_step`, file row = `y_first + y`, file column = `x_first + x`.

## Known limits

- One zip directly inside one plain tar. A tar.gz, a zip in a zip, a tar in a tar, or a zip split over several
  tar members is not read. A sparse tar member is not seen; an encrypted zip member and one packed with a
  method other than stored or deflate fail at open.
- The whole tar's headers are walked at every open (a name written twice is the later entry). That is one 1 MiB
  block per header at most, cached by `io` after the first array; a tar of very many small files costs up to
  its own size.
- A deflated member is held inflated in memory, as far as it was read, for as long as its array lives: fine for
  the example's 13 MB stacks, a `MemoryError` for a member near the job's memory limit.
- A compressed, tiled or multi-sample page is decoded whole, even for a small region. Of an uncompressed page
  the rows are cut in the file but not the columns.
- Only `series[0]`; other series and pyramid levels are ignored. No `channel` param: a file with a channel axis
  keeps it.
- `harness fetch` of a binding stages the whole tar (the url is all it knows), 746 MB for the example; the
  snippet then reads the cached file in place.
- `voxel_size_nm` units other than nm/µm/mm are treated as unknown.

## Example

`examples/pnnl-33649-trailmap-noradrenergic-axons.yaml`: nine cubes of light-sheet volume with expert axon
annotations (TrailMap classes). `35673_….tar` (746,393,600 bytes) holds `data.zip` (79,901,663 bytes, at tar
byte 20,118,528), whose members are deflated: `data/volumes/cubeN_188.tif` (ImageJ stack, zyx 188x188x188
uint16 big-endian, 1.866 x 1.866 x 2 µm, uncompressed) and `data/labels/cubeN_label.tif` (plain 160-page TIFF,
160x160 uint8, ids 1, 2 and 4). Measured on the files:

- The label is the raw's central 160^3. On cubes 1, 2 and 5 the raw's mean under axon pixels less its mean
  under background pixels peaks at the offset (14, 14, 14) among all even offsets 0..28 per axis (704, 832 and
  1032 grey levels); one voxel off on any axis is lower, and the label flipped in y or x or transposed gives
  under 40.
- In every label file the planes 14, 34, …, 154 are annotated: they hold no 0 (unlabeled) pixel. Every other
  plane is 0 throughout, but for plane 96 of cube 2, annotated as well, which the binding leaves out.
- The labels of cubes 7, 8 and 9 are one and the same file (same CRC) and hold background alone.

So each raw is bound as `z_first: 28, z_last: 168, z_step: 20`, `y`/`x` 14..173 and its label as
`z_first: 14, z_last: 154, z_step: 20`: 8x160x160 each, every plane annotated edge to edge. `harness smoke` of the
18 arrays fetched 84,742,144 bytes (the tar's headers and all of `data.zip`); `harness crop --n 4` made 4 crops
of 160x160 with no rejection. The example binding's `snippets_commit` is the commit before this snippet's own (a
binding can't name the commit that adds it); a binding written by the worker names a commit that contains the
snippet.
