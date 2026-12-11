# tiff-rar5-glob-krokicki-133

Reads single-page TIFF files that are members of a **RAR 5 archive** and presents them as one array: one member
per z plane, in the order of a key taken from each member's name, or no z axis for a single member. Grey pages
are returned as stored (`zyx`: float or integer images, id masks), palette pages as their stored indices, pages
with samples (RGB, RGBA) with a `c` axis (`zcyx`), all samples or the ones a param chooses.

It exists because no dependency on the allowlist reads RAR and a snippet may not run `unrar`: the zip, tar.gz
and 7z snippets fail on the archive's first bytes (`Rar!\x1a\x07\x01\x00`). The snippet carries its own RAR 5
reader, headers and decompression, in `snippet.py`.

- **URL and `members`.** `urls` holds the plain URL of the archive (several archives are concatenated in the
  order given). `members` (required) is a glob over the full member names (`fnmatch` syntax, case-sensitive;
  `*` also crosses `/`), e.g. `Control_Dataset/Images/*.tif`, or one member's full name. A `<url>::<member>`
  URL is refused: that form is a zip member's address, which `harness fetch` and `harness list` expand through
  a zip directory. A glob leaves out macOS sidecars (`__MACOSX/...`, `._name`). **How to choose it:** bind any
  glob. When it matches nothing, the error lists the archive's files by folder (count and first six names of
  each), so folders and naming are read from it; `harness list` and `harness describe` do not read RAR.
- **Order.** The members of one archive are ordered by key, runs of digits compared as numbers (`9.tif` before
  `10.tif`, and `7_EM1.tif` before `4946_3.tif`), ties by the key's text. The archive's own order is not used.
- **`key`** (optional): a regular expression (Python `re`, searched in the whole member name). A member's key
  is what the expression's one group matches, or the whole match without a group. Default: the member's file
  name without its folders, the same for `Images/a7.tif` and `GroundTruth_Instance/a7.tif`. A chosen member the
  expression gives no key raises, and so does a key two members of one archive share. **How to choose it:**
  leave it out when a raw and its label have the same file name in different folders; otherwise write for each
  array an expression that captures the part the names share.
- **`pair_members`, `pair_key`** (optional, on a label): the `members` and `key` of the array it pairs with, in
  the same archives. `open_array` takes that array's keys as it takes them itself (from the headers, no TIFF
  is opened) and raises unless they equal this array's keys plane for plane, naming the keys found on one side
  only and the first plane that differs. Without them the pairing rests on the binding's `reasons`: the harness
  compares shapes only.
- **`palette`** (`index`; required for palette members, refused for others). A palette (indexed-colour) TIFF
  stores an index per pixel and a colour map; ImageJ and QuPath save label images this way, the ids being the
  indices and the map only their display colours. With `palette: index` the array holds the stored indices.
  Without it open raises, giving the page layout and the map's first colours
  (`256 colours, 0 = (0, 0, 0), 1 = (231, 10, 156), ...`). **How to choose it:** set it when that error
  appears and the stored values are what is wanted; the colours themselves are not returned by this snippet.
- **`channels`** (optional, members with samples): the 0-based samples that become the `c` axis, in the order
  given. **`channel`** (optional, exclusive with it): the one sample to present, without a `c` axis. Without
  either, `c` holds every sample in file order (0, 1, 2 = red, green, blue for RGB; an alpha or extra sample
  follows). **How to choose them:** from what the record says the samples are. An index the files do not have
  raises with their layout (`uint8 cyx (3, 520, 696) (RGB)`) and sample indices; either param on members
  without samples raises and says so.
- **Files.** Every chosen member must be a TIFF of exactly one page (grey, palette, or with samples stored
  contiguous or as separate planes), and all members of an array must have one shape, dtype and photometric
  interpretation. This is checked at open on every member's TIFF header; the error lists each layout with its
  count and its members, which is how one `members` per layout is chosen (a narrower glob such as
  `*_000[24].tif`, or one name). A 4-byte grey page reports its dtype (`float32`, `uint32`), an RGB(A) page
  its samples, so the two are told apart at open.
- **Axes.** Pages without samples: `zyx`; with samples: `zcyx`; with `channel`: `zyx`. With one member the `z`
  axis is dropped (`yx`, `cyx`). z is the order of the files, not a depth.
- **Values** are the stored samples, unchanged, in the file's dtype (native byte order; the files may be little
  or big endian). A min-is-white page is not inverted, label values are not renumbered.
- **Voxel size.** `x` and `y` from `XResolution` / `YResolution`, in the unit ImageJ's description states
  (`unit=µm`, nm, mm, ...), or in centimetres when `ResolutionUnit` is centimetre. Pixels per inch are a
  print density and give `None`, as does a file without these tags. For a stack, each axis gets the middle one
  of the members' values when none of them is more than 1 % from it; otherwise the array has `None`.
- **Access.** `plane`: a member is one plane. RAR data can only be unpacked from a member's first byte, so a
  read costs the member up to the last row asked for, and no more: for an uncompressed page whose strips lie
  one behind the other (ImageJ's layout) the unpacker stops at the block that holds that row. A page that TIFF
  itself compresses, tiles or stores as separate sample planes is unpacked and decoded whole by tifffile. The
  member read last is kept with what is unpacked of it, so further crops of one plane continue from there.

## The RAR 5 reader

- **Container.** The signature, then headers with a CRC-32 each (checked): main, file, service, end. Files
  are taken from the file headers (name, packed and unpacked size, CRC-32, method, flags); directories and
  service records (quick-open data, recovery record) are passed over. No data is read to list an archive.
- **Stored members** (method 0) are read as they are.
- **Compressed members** (methods 1 to 5, compression version 0, any dictionary size) are unpacked by an
  implementation of RAR 5's algorithm: blocks with a checksummed header, Huffman code lengths coded by a
  20-symbol code, the four Huffman tables (306 literal/length, 64 distance, 16 low-distance, 44 repeat-length
  symbols), matches with the four last distances, and the filters delta (the one WinRAR puts on image data),
  x86 E8, x86 E8/E9 and ARM. Decoding is resumable block by block, which is what lets open read a TIFF header
  and a crop its rows without unpacking the rest.
- **CRC-32.** A member unpacked to its end is compared with the CRC-32 of its header and raises when it
  differs. A member read in part (a header at open, the rows above a crop) cannot be checked.
- **Refused**, with the reason, at open: a RAR 4 archive (`Rar!\x1a\x07\x00`), an archive that is one volume
  of several, encrypted headers; and for a chosen member: a solid archive, encryption, compression version 1
  (RAR 7 dictionaries), an unknown unpacked size. Members the glob does not choose may be any of these.

## Known limits

- Bytes: every archive an array names is fetched whole, even for one member.
- Time: the unpacker is pure Python, about 4 MB of output a second on noisy image data (1 s for a 4.2 MB
  float32 image here) and far faster on masks (0.02 s for 1 MB). Open unpacks each chosen member as far as its
  TIFF tags: 0.02 s a member here, where ImageJ wrote the tags first; a TIFF with its tags behind the pixels
  is unpacked whole at open.
- Memory: the packed and unpacked bytes of one member (twice the unpacked size while filters are undone), not a
  sliding window: a member of several GB will not fit.
- Tested on real data: non-solid archives written by WinRAR with method 3 (dictionaries of 4 and 8 MiB) and
  the delta filter with 1, 2 and 4 channels; all 24 members of the two archives unpack to their CRC-32. Stored
  members, and the TIFF variants this dataset does not have (RGB, separate planes, LZW, deflate, several
  strips, centimetre resolution), were read from archives of stored members written for the test. The x86 and
  ARM filters were compared with a literal transcription of unrar's loops on random bytes, not met in an
  archive; methods 1, 2, 4 and 5 share method 3's format and were not met either. A defect there would show
  as a CRC-32 error, not as wrong pixels.
- Refused at open, naming the member: not a TIFF, a TIFF of several pages or series (stacks, hyperstacks,
  pyramids), members of several layouts. One array per layout.
- OME-XML and other calibration than the resolution tags are not read.

## Example

`examples/zenodo-8351731-aimseg-corpus-callosum-tem.yaml`: AimSeg (Zenodo 8351731), TEM of mouse corpus
callosum with manual ground truth of myelinated fibres. Two archives, both RAR 5, not solid, method 3:
`Validation_Dataset_v1.rar` (14,593,663 bytes, 15 files) and `Control_Dataset.rar` (8,790,857 bytes, 9 files),
each with `Images/`, `GroundTruth_Instance/` and `GroundTruth_Semantic/` holding the same file names. All
files are ImageJ TIFFs of one uncompressed strip.

| array | members | layout |
|---|---|---|
| raw 0 | `Validation_Dataset_v1/Images/*.tif` (5) | `zyx` (5, 1024, 1024) float32, big endian |
| raw 1 | `Control_Dataset/Images/*_0001.tif` (1) | `yx` (1024, 1023) float32, little endian |
| raw 2 | `Control_Dataset/Images/*_000[24].tif` (2) | `zyx` (2, 1023, 1022) float32 |
| labels | the same globs in `GroundTruth_Instance/` and `GroundTruth_Semantic/` | uint8 palette, the raw's grid |

- The control images are not one size (1024 x 1023 once, 1023 x 1022 twice), so the archive binds as two raws;
  `members: Control_Dataset/Images/*.tif` raises with the two layouts and their members.
- Images are float32 grey, not RGB(A): about 31,000 to 180,000, the 4 bytes a pixel that the record guessed
  from the sizes. z of raw 0 is `7_EM1_3_10D_N_P_0002`, `7_EM1_3_10D_N_P_0004`, `8_E72_18_0014`,
  `4946_3_1_72_18_0003`, `E72_21_0003` (digit runs as numbers), the same for its labels.
- Instance masks: palette indices 0 = background, 1 ... N without gaps per image (N = 77 to 135), one id per
  myelinated fibre. Semantic masks: indices 0 ... 3 on exactly the pixels the instance mask labels; by their
  nesting in all 8 images, 1 (map colour blue) borders the background, 2 (red) lies inside 1 and 3 (yellow)
  inside 2: compact myelin, inner tongue and axon, the three classes the record names.
- Voxel size from the files: `XResolution` 118.790140 pixels per ImageJ unit µm, 8.4182 nm, as the record
  states, for the validation set (its members state 8.4182 to 8.4223 nm); 8.42 to 8.43 nm for the control
  images, which were resized to slightly other sizes.

Every plane of the nine arrays, read whole, as random 256 x 256 crops and by strided rows, was compared with
`tifffile.imread` of the member unpacked to a file whose CRC-32 equals the archive's: equal.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
