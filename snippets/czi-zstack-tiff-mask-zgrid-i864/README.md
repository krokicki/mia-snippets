# czi-zstack-tiff-mask-zgrid-i864

Reads one **Zeiss CZI z-stack** at a plain HTTP(S) URL (S3 included) by byte range, as `czyx` or one channel as
`zyx`; and, as its label form, the multi-page integer **TIFF** that segments such a stack, placed on the stack's
z planes.

No CZI library is on the harness allowlist, so `snippet.py` parses the ZISRAW container itself (`struct`): the
`ZISRAWFILE` header, the `ZISRAWDIRECTORY` subblock directory, the head of each `ZISRAWSUBBLOCK` it reads, and
the `ZISRAWMETADATA` XML for the voxel size and the channel names.

## Stack form: `urls: [<one .czi>]`

- **What is read.** One scene, no mosaic, one time point: one full-resolution subblock per (channel, z), each a
  whole yx plane. `c` and `z` are the sorted `C` and `Z` starts of the subblocks, `y`/`x` their size, `dtype`
  the directory's pixel type (Gray8 `uint8`, Gray16 `uint16`, Gray32Float `float32`). `c` is kept for a file
  with one channel, `z` for one with one plane.
- **`channel`** (optional): 0-based index in the CZI's channel order, the subblocks' `C` index, which is the
  order of `Metadata/Information/Image/Dimensions/Channels`. The array is then `zyx`. Without it the array is
  `czyx` with every channel, and the harness draws crops from all of them. An index the file does not have
  raises an error that lists the channels as the file describes them, e.g.
  `0: ChS1 (excitation 514 nm, detection 518-535 nm), 1: Ch2 (detection 611-656 nm)`: choose from that list
  (bind any index out of range, such as 99, to get it) and say in the binding why one channel is the raw.
- **Voxel size.** `Metadata/Scaling/Items/Distance[@Id=X|Y|Z]/Value`, which CZI states in metres, times 1e9.
  `None` unless the file gives all three.
- **Access `plane`.** A subblock is uncompressed, so a plane's pixels are one little-endian block. `open_array`
  reads the header, the directory (at the file's end) and the XML, no pixel. `read` reads, for each plane of
  the region, the subblock's 288-byte head and one byte range, the rows asked for at full width. (`io` fetches
  in 1 MiB blocks.) A server without Range support is staged whole (access `file`).
- **Refused at open**, with the reason: compressed subblocks (JPEG, LZW, JPEG XR, zstd); a colour or complex
  pixel type; subblocks that differ in X or Y (the tiles of a mosaic); more than one scene, time point or other
  index besides C and Z; a (channel, z) grid with holes or duplicates; a multi-part file. Pyramid subblocks
  (stored size smaller than the extent they cover) are skipped, not counted. These refusals and the skip were
  tested on synthetic files only; the tested dataset has none of them.

## Mask form: `urls: [<mask .tif>, <its .czi>]`, no params

For a segmentation that has its stack's y and x but another number of z planes, because it was made on a copy
of the stack resampled along z to the xy pixel size. The harness needs a label with its raw's shape, so the
array this form returns has the **CZI's** z planes (`zyx`, the mask's dtype):

```
label[z] = mask page floor((z + 0.5) * pages / planes)        # the page that holds raw plane z's centre
```

- The two URLs may come in either order; the files are told apart by their first four bytes. Of the CZI only
  the header, directory and XML are read (shape and voxel size), never a pixel.
- **The mask**: every page of the TIFF is one plane, in file order. All pages must be 2D, of one size (the
  CZI's y and x) and of one integer or boolean dtype, which is kept. z is the number of pages the file has.
- **The page count is checked, not assumed.** The pages are taken to span the stack's depth. That holds when
  there is one page per plane (the rule is then the identity), or when the page count is within one of
  `planes * z step / xy pixel size` by the CZI's own scaling (38 planes of 500 nm over 345.94 nm: 54.92, the
  mask has 55). Any other count raises an error with the three numbers, and so does a difference in count
  when the CZI states no scaling. There is no param to override it: a mask that fails the check is not known
  to lie on this stack.
- `voxel_size_nm` is the CZI's, because the array is on the CZI's grid; the TIFF's own calibration is not
  consulted (the tested masks say 1 micron spacing, which is uncalibrated).
- **Access `plane`.** An uncompressed page is read as a byte range, the rows asked for; a compressed page is
  decoded whole by `tifffile`. Only the pages a region's planes map to are read.

**Why this is in a reader.** A snippet must not resample (SPEC §2). This form does not make any value: each
plane returned is one page of the file as stored, nothing is interpolated or averaged. It states where the
file's pages lie on the raw grid, as `czi-plane-tiff-grid` does for a mask on a coarser xy grid. What it does
do is leave pages out: with more pages than planes (55 for 38) a third of the pages are never returned, so an
object that exists on one skipped page only is not seen. Whether that belongs in a snippet or in the harness is
the reviewer's call; if the harness learns to pair a label by a scale, bind the TIFF with a TIFF snippet and
supersede this form.

**Known limits of the mask form.**

- *The placement is inferred, not documented.* The deposit does not say how the masks were made. The evidence
  is in the numbers: for all 37 pairs of `annotation_file_list.tsv` the page count is
  `round(planes * 500 / 345.94)` on the same 512x1024 grid. In the tested pair, the raw plane whose wall
  channel best matches the cell borders of mask page k (pages 8 to 50, peak found between planes) follows a
  line of slope 0.686 raw planes per page (38/55 = 0.691), 0.33 raw planes below the rule: under one page. The
  rule cannot be told from one that pins the first and last planes (`k * 37 / 54`), which differs from it by at
  most 0.16 planes. Plane by plane, the page whose borders best match raw plane z is the rule's page for 24 of
  the planes 6 to 37 and one page off for the other 8; planes 0 to 5, at the root's surface, give no clear
  best page.
- *Ends.* The first and last raw planes take the first and last pages; whatever the producer's resampling did
  at the ends is within the same fraction of a plane.
- An ImageJ stack over 4 GB (one IFD, all planes behind it) is refused: its planes are not one page each.
- Each mask needs its own CZI URL, so the files of a pair must be known (here: `annotation_file_list.tsv`,
  column `Source image`).

## Tested on

`s-biad962-arabidopsis-root-cell-masks` (examples/): proofread cell segmentations of confocal stacks of
Arabidopsis root tips; the stacks are in the source study S-BIAD425. Pair `Ler_FLCVenus_root1`: the CZI
(40.0 MB) is czyx 2x38x512x1024 uint8, 76 uncompressed Gray8 subblocks, voxel size x/y 345.94 nm, z 500 nm;
the mask TIFF (57.7 MB) has 55 uncompressed uint16 pages of 512x1024, read as zyx 38x512x1024. Checked on local
copies of the two files: the raw equals the subblocks' bytes read directly, the label equals the TIFF's pages
at the rule's indices, for whole arrays and for random regions (ints, slices, steps); outlines of the placed
mask drawn over the wall channel follow the cell walls at planes 8, 20 and 32 with no flip or offset. Smoke
fetched 4,314,628 bytes. The headers of all 37 pairs were read once by range: every CZI is 2 channels of
uncompressed Gray8 512x1024 with 38 to 76 planes, every mask passes the page-count check.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
