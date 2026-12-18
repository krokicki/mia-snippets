# czi-zstack-zip-member-i892

Reads one **Zeiss CZI confocal z-stack that is a member of a zip**, `<zip url>::<member>.czi`, as `czyx`, or
one channel of it as `zyx`. Written for a Zenodo deposit that keeps 23 LSM stacks (6 channels, 21 to 34 planes,
Gray16) as Deflate members of one 2.4 GB zip.

No CZI library is on the harness allowlist, so `snippet.py` parses the ZISRAW container itself (`struct`): the
`ZISRAWFILE` header, the `ZISRAWDIRECTORY` subblock directory, the head of each `ZISRAWSUBBLOCK` it reads, and
the `ZISRAWMETADATA` XML for the voxel size and the channel names.

## What is read

- **`urls`: one url, one stack.** `<zip url>::<member>` for a member, or a plain HTTP(S)/S3 url of a `.czi`.
  A zip of several stacks is one raw entry per member: the stacks differ in shape and voxel size, and each is
  its own array. Globs are not taken. A zip made on macOS also holds `__MACOSX/.../._<name>.czi` entries
  (AppleDouble metadata, a few hundred bytes); given one, the snippet says so and reads nothing.
- **The stack.** One scene, no mosaic, one time point: one full-resolution subblock per (channel, z), each a
  whole yx plane. `c` and `z` are the sorted `C` and `Z` starts of the subblocks, `y`/`x` their size, `dtype`
  the directory's pixel type (Gray8 `uint8`, Gray16 `uint16`, Gray32Float `float32`). `c` is kept for a file
  with one channel, `z` for one with one plane. The pixel type is the subblocks' own: the tested files' XML
  says `Gray8` under each channel while the subblocks, and the image's `PixelType`, are Gray16 with values to
  65535.
- **Voxel size.** `Metadata/Scaling/Items/Distance[@Id=X|Y|Z]/Value`, which CZI states in metres, times 1e9,
  for the axes the file states; `None` when it states none. It is per file (the tested deposit's stacks differ).
- **Deflated member: access `file`.** The subblock directory and the XML lie at the end of a CZI, behind the
  pixels, and a Deflate stream can only be entered at its start, so nothing of the stack is known before the
  whole member is inflated. `io.open` raises `NeedsFetch` for such a member and the snippet takes it with
  `io.fetch`, which inflates it into the dataset cache and checks its size and CRC. **Opening an array costs
  the member's compressed size** (51.9 MB for the tested one, 76 to 262 MB uncompressed over the deposit);
  reads after that are local and take only the rows asked for.
- **Stored member or plain url: access `plane`.** Read by byte range: `open_array` reads the header, the
  directory and the XML, no pixel; `read` reads, for each plane of the region, the subblock's 288-byte head and
  one range, the rows asked for at full width (`io` fetches in 1 MiB blocks).
- The subblocks are found through the directory, never by position: the tested files keep attachment, metadata
  and `DELETED` segments between the first z plane's subblocks and the rest. Each subblock's own copy of its
  directory entry and its data size are checked against the directory before its pixels are returned.

## Params

- **`channel`** (optional): 0-based index in the CZI's channel order, the subblocks' `C` index, which is the
  order of `Metadata/Information/Image/Dimensions/Channels`. The array is then `zyx`. Without it the array is
  `czyx` with every channel, and the harness draws crops from all of them. An index the file does not have
  raises an error that lists the channels as the file describes them (name, fluorophore, excitation,
  detection range), e.g. for the tested stack

  ```
  params.channel 99 is not a channel of this CZI; it has 6: 0: Ch1-T1 (EBFP, excitation 405 nm, detection
  371-469 nm), 1: Ch2-T1 (R14H4 RFP, excitation 561 nm, detection 621-758 nm), 2: T PMT-T1, 3: ChS1-T2 (EGFP,
  excitation 488 nm, detection 490-517 nm), 4: Ch2-T2 (mRFP1.2, excitation 488 nm, detection 621-758 nm),
  5: Ch2-T3 (mCherry, excitation 633 nm, detection 621-758 nm)
  ```

  Choose from that list (bind any index out of range, such as 99, to get it) and say in the binding why one
  channel is the raw. `T PMT` is the transmitted-light detector, not a fluorescence channel. The fluorophore
  names are what the acquisition software was told, not checked against the sample.

## Refused at open, with the reason

Compressed subblocks (JPEG, LZW, JPEG XR, zstd); a colour or complex pixel type; subblocks of several pixel
types; subblocks that differ in X or Y (the tiles of a mosaic); more than one scene, time point or other index
besides C and Z (the error names the dimension and its range); a (channel, z) grid with holes or duplicates; a
multi-part file; a file that does not start with `ZISRAWFILE`. Pyramid subblocks (stored size smaller than the
extent they cover) are skipped, not counted. A member the zip does not have is `io`'s `KeyError`; `harness
list <zip url>` names the members.

## Known limits

- A deflated member is staged whole, so a binding of all 23 stacks of the tested deposit fetches the whole zip
  (2.38 GB) before its first crop. There is no cheaper way to a deflated CZI's directory.
- One channel list is assumed for the file: the names are matched to `C` indices by position in the XML, and
  channels beyond the XML's list are `unnamed`.
- The refusals, the pyramid skip, Gray8 and Gray32Float, the stored-member and plain-url paths, and a subblock
  with metadata before its pixels were tested on synthetic files only; the tested deposit has none of them.

## Tested on

`zenodo-5348591-male-neuropeptide-reporters-neuropal` (examples/): NeuroPAL adult male *C. elegans* heads and
tails with a GFP neuropeptide reporter, Zeiss LSM, one zip on Zenodo. The bound member, `nlp-51/..._male_head_
a3_5-6-21.czi` (75,969,760 bytes, 51,896,626 deflated), is czyx 6x21x309x972 uint16, 126 uncompressed Gray16
subblocks, voxel size x/y 207.50 nm, z 1217.37 nm. Smoke from an empty cache fetched 52,447,076 bytes; `harness
crop --n 4` made 4 crops. Two more members were read the same way: `flp-3/34_AMp.czi` (6x26x406x1065, x/y
217.03 nm, z 1021.46 nm) and `flp-27/..._male_tail_a7_3-15-21.czi` (6x34x567x980, x/y 132.33 nm, z 1021.46 nm).
For each of the three, the whole array, 300 random regions (ints, slices, steps, reversed) and each single
channel equal the pixels taken by walking the file's segments from its start, without the directory. The
per-channel maximum projection of the bound stack shows the worm's head nuclei in the five fluorescence channels
and the worm's outline in `T PMT-T1`, rows and columns unsheared. The other 20 members were not opened.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
