# tiff-targz-object-masks-krokicki-80

Reads TIFF members of a gzip-compressed tar archive (`.tar.gz`), each either a plain TIFF (`.tif`, `.tiff`) or
one gzipped once more inside the tar (`.tif.gz`, `.tiff.gz`):

- with `member`, **one member as its own array**: its pages stacked as `z` (`zyx`), `yx` for a single page;
- with `objects`, **every member a pattern selects as one array of instance ids**: each member is one object's
  mask on the full grid of the image it belongs to, and the array is 0 where no mask is set and elsewhere the
  number of the mask that is.

Exactly one URL per array: the archive's plain URL. Members are named by params, not by `<url>::<member>`,
because `io` reads `::` as a zip member.

It exists because `tiff-targz-members` reads one member only (one object of a field, not the field's label),
refuses a `.tif.gz` member, and inflates 8 MiB of the archive at a time with no bound on what comes out: object
masks are nearly all zeros, 8 MiB of them inflate to gigabytes, and the scan to the end of an archive that keeps
its masks there fails with a `MemoryError`.

## How the archive is read

A tar.gz has no index and cannot be read by range: a member is reached by inflating the archive from its first
byte. The snippet opens the archive with `io.open` and asks for 8 MiB of compressed bytes at a time (one range
request), so an array costs every compressed byte up to the end of the last member it needs, rounded up to
8 MiB, and nothing behind it. The archive is never fetched whole, unless the server answers no range requests
(`NeedsFetch`), where `io.fetch` stages it. `io` caches the blocks, so the arrays of one archive pay for it once.

- **Bounded memory.** The inflated stream is never held. `zlib` is given 16 KiB of compressed bytes at a time
  and asked for at most 4 MiB of output, and what lies between the members wanted is dropped as it is produced.
  Scanning all of `157.tar.gz` (1.34 GB, 20 GB inflated, 325 files) peaked at 97 MB of memory.
- **Saved inflate states.** At every member's start, and every 32 MiB of inflated bytes, the snippet keeps a
  copy of the inflate state (`zlib`'s `Decompress.copy`, about 50 kB each: 625 of them for `157.tar.gz`). A
  read behind the current position starts from the nearest state before it, not from the archive's start, so a
  member that was passed once is read again by inflating at most 32 MiB before it.
- **One scan per archive and job.** The list of members and the saved states are shared by every array that
  the same `io` opens on the same URL, and the scan goes only as far as an array needs: a `member` near the
  start costs the archive's start, the first `objects` array inflates it to its end (71 s for `157.tar.gz`
  with the download, 30 s from `io`'s cache), and later arrays of that archive find the members listed.
- **`.gz` members** are inflated a second time, by the same reader stacked on the member's bytes. A gzip file
  of several streams (one after the other, zero padding between them) is read as their concatenation, at both
  levels.

## Params

- **`member`** (optional): one member, read as it is. Its full name in the tar, or an `fnmatch` pattern for it
  (`*`, `?`, `[..]`; `*` also matches `/`). The first regular file in archive order that matches is read.
  Default, when `objects` is not set either: the first member whose name ends in `.tif`, `.tiff`, `.tif.gz` or
  `.tiff.gz`. Bind a member by its full name when it is known.
- **`objects`** (optional, excludes `member`): an `fnmatch` pattern for the mask members of one image, e.g.
  `157/masks_nuclei/*_c0_g000_mask-[0-9][0-9][0-9].tif`. Every regular file that matches is read; they must all
  have the axes and shape of the first. **Ids**: the members are sorted by name and numbered from 1, and a voxel
  takes the number of the mask that is nonzero there (the highest, where masks overlap). The values a mask
  itself holds are not used (the masks looked at hold one value each, the object's number in its file
  name): nothing says they differ between the masks of one image. The dtype is
  uint16, or uint32 for 65536 masks and more. The pattern has to select the masks of one image and nothing
  else: the snippet does not know which image a mask belongs to, the binding's `reasons` say how the pattern
  was narrowed (here by the sub-volume token `_g000_`).

**Choosing them.** `harness list` and `harness describe` do not list a tar.gz. A `member` or `objects` that
matches nothing raises an error that names what the archive holds: its first 12 folders in archive order, each with the
number of its files and its TIFF names (the first four and last two where there are more than six). To see an
unknown archive, run smoke with a `member` that cannot match (it inflates the whole archive, as any `objects`
does). An `objects` array says nothing when the pattern selects too few masks; count them in that listing.

## The arrays

- **Axes and shape.** A member's pages must all have one shape and dtype: one page is the page's axes (`yx`, or
  `yxc` for RGB samples), several pages are stacked as `z`. Size-1 axes other than y and x are dropped. Any
  compression tifffile and imagecodecs decode is read. An ImageJ hyperstack whose metadata state more than one
  channel or frame is refused: its pages are not z alone.
- **Row order.** Pixels are returned in the rows' stored order. The TIFF `Orientation` tag is not applied: the
  mask files of the tested dataset carry `Orientation = 4` (bottom-left) and lie on their images as stored
  (see the example).
- **Access.** A `member` array is `plane`: `open_array` reads the TIFF's header and page directories through
  the inflated stream (keeping the last 8 MiB it read, in 1 MiB blocks, because a TIFF reader goes back and forth
  in the file), and `read` decodes only the pages it is asked for, each from the saved state before it. A
  `.gz` member is inflated once to its end at open, since its length is not known otherwise. An `objects`
  array is `file`: `open_array` reads the first mask's header for the shape; the first `read` reads every mask,
  one at a time and whole (one mask's inflated bytes are in memory while it is drawn), and keeps the drawn
  ids. The four `objects` arrays read last keep theirs; a fifth lets the oldest go, which is drawn again when it
  is read again.
- **Voxel size.** y and x from `XResolution`/`YResolution`: in ImageJ's `unit` for an ImageJ TIFF, or in
  centimetres for another TIFF whose `ResolutionUnit` is centimetre (as Bio-Formats writes a pixel size; inch,
  the tag's default, is taken as a print resolution and ignored). z from ImageJ's `spacing` only. `None` when
  the file says none of it; an `objects` array reports what its first mask says.

## Known limits

- Bytes: a member deep in a large archive, and any `objects` array, cost the archive's compressed bytes up to
  the member, or all of them (the dataset's archives are 0.26 to 8.0 GB); that can pass the job's byte cap
  (`BudgetExceeded`). Time: a first scan inflates everything before the member, about 0.3 GB of inflated bytes
  a second.
- Memory: the saved states (about 50 kB per member and per 32 MiB inflated), one drawn label array per
  `objects` array among the last four read, and during a draw one mask's inflated bytes twice over.
- The masks of an `objects` array that differ in axes or shape from the first are refused at the first read,
  not at open; a mask with samples per pixel is refused at open.
- A member is read alone: a multi-file OME-TIFF or a companion file is not followed. A member's pages are one
  axis (z); a hyperstack of several page axes is not split. Channels in separate files are separate arrays.
- Only `.tar.gz`; a plain `.tar` is not read (the error says the file is not a gzip stream). The members and
  saved states of an archive stay in memory for the life of the process.
- Refused with a message naming the cause: a member that is not a TIFF, pages of several shapes or dtypes in
  one member, a gzip stream that is cut short, a file that is not a tar under its gzip coding.

## Example

`examples/socr-3d-fibroblast-pc3-nuclei-nucleoli.yaml`: the SOCR 3D cell nuclear morphology dataset, one tar.gz
per microscope run with the DAPI, fibrillarin and EtBr sub-volumes (`<base>_c{0,1,2}_gNNN.tif`, 1024x1024xZ)
and one mask TIFF per segmented nucleus (`masks_nuclei/<base>_c0_gNNN_mask-MMM.tif`) and nucleolus
(`masks_nucleoli/<base>_c0_gNNN_mask-MMM-nucleoli-KKK.tif`). The binding reads sub-volume g000 of two runs:

- `157.tar.gz` (1,341,571,717 bytes; fibroblasts, plain `.tif` members; 16 sub-volumes, 180 nucleolus and 88
  nucleus masks, the nucleus masks the archive's last members): raw c0 zyx 31x1024x1024 uint8, 3 nuclei and
  5 nucleoli as uint16 ids;
- `168.tar.gz` (257,596,306 bytes; PC3, `.tif.gz` members): raw c0 zyx 80x1024x1024 uint8, 8 nuclei and 14
  nucleoli.

Smoke fetched 1,599,168,023 bytes (both archives whole) and passed under the harness's default memory limit.
Checked on the real files: the nuclei masks as stored lie on the DAPI signal (mean c0 inside the masks 46.7
against 0.2 outside in run 157, 62.8 against 2.0 in run 168; with the rows flipped, as `Orientation = 4` would
have it, 2.7 and 8.2), z is not reversed (41.6 and 57.0 when flipped), and every nucleolus voxel of run 157
g000 lies inside a nucleus mask. The c0 files state 131.788 nm in y and x (ImageJ unit `cm`) and no z spacing;
the masks state no pixel size. The example binding's `snippets_commit` is the commit before this snippet's own
(a binding can't name the commit that adds it); a binding written by the worker names a commit that contains
the snippet.
