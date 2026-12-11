# tiff-stack-rar5-member-krokicki-199

Reads **one TIFF stack that is a member of a RAR 5 archive** as one volume: a grey page per z plane, `zyx`. The
archive is read by range requests: the member is found from the archive's headers and only its own packed bytes
are taken, so one 7 MB block of a 6 GB archive costs about 8 MB, not the archive.

It exists because no dependency on the allowlist reads RAR and a snippet may not run `unrar`: the zip, tar.gz
and 7z snippets fail on the archive's first bytes (`Rar!\x1a\x07\x01\x00`). `tiff-rar5-glob-krokicki-133` reads
RAR 5 too, but fetches the archive whole and stacks members of one page each; this one is for archives too large
to fetch whose members are volumes. The RAR 5 decoder is that snippet's, here fed its packed bytes piece by piece.

- **URL and `member`.** `urls` holds one url, the archive's plain url. `member` (required) is the member's full
  name (`images/0006-36_23_14-0_0_0.tif`), or a glob that exactly one member matches (`fnmatch` syntax,
  case-sensitive; `*` also crosses `/`). A `<url>::<member>` url is refused: that form is a zip member's
  address, which `harness fetch` and `harness list` expand through a zip directory. **How to choose it:** bind
  any name. When `member` is missing, matches nothing or matches several members, the error lists the archive's
  files by folder (count and first six names of each); `harness list` and `harness describe` do not read RAR.
- **One member is one array.** Each further volume is a further entry of the binding's `raw` (and its mask a
  further label with its `pairs_with`). A raw and its label are paired by the binding, by name; the snippet
  compares nothing between arrays.
- **Files.** The member must be a TIFF whose pages are grey (one sample a pixel, not palette) and all of one
  shape and dtype, each page one z plane: what `tifffile.imwrite` makes of a 3D array, or an ImageJ stack of
  slices. The number of planes is taken from the first page where it says it (tifffile's `{"shape": [...]}`
  description, ImageJ's `images=`), else the pages are counted, which unpacks the member to its last page at
  open. Refused at open, with the file's layout: RGB or palette pages, a described shape of more than three
  dimensions, an ImageJ hyperstack (channels or frames), a member that is not a TIFF. A later page of another
  shape or dtype, or a page the file does not have, raises at the read that meets it.
- **Axes.** `zyx`, z being the page index; a member of one page is `yx`.
- **Values** are the stored samples, unchanged, in the file's dtype (native byte order). A soft mask stays the
  graded values it is; nothing is thresholded or renumbered.
- **Voxel size.** `x` and `y` from `XResolution` / `YResolution` in the unit ImageJ's description states
  (`unit=µm`, nm, mm, ...), or in centimetres when `ResolutionUnit` is centimetre, and `z` from ImageJ's
  `spacing`. Pixels per inch and files without a unit (the ones tested) give `None`.
- **Access.** `file`: RAR data can only be unpacked from a member's first byte, so a region costs the member up
  to the last page asked for, bytes and time, and no more; what is unpacked is kept, so the next crop of the
  same member continues from there. Open unpacks as far as the first page's tags.

## The RAR 5 reader

- **Container.** The signature, then headers with a CRC-32 each (checked): main, file, service, end. The main
  header's locator record says where the **quick-open record** is, which WinRAR writes at the archive's end
  with copies of the file headers; the snippet takes the copies (each has its own CRC-32) and reads at its place
  only a header the record leaves out (it lacks 2 of 852 in `mask.rar`, 97 of 852 in `swc.rar`). Listing
  `images.rar` is two reads, its first and last MiB. An archive without the record, or with an unreadable one,
  is walked header by header, one small range read a file. No packed data is read to list an archive.
- **Stored members** (method 0) are read as they are.
- **Compressed members** (methods 1 to 5, compression version 0, any dictionary size): blocks with a
  checksummed header, Huffman code lengths coded by a 20-symbol code, the four Huffman tables (306
  literal/length, 64 distance, 16 low-distance, 44 repeat-length symbols), matches with the four last
  distances, and the filters delta, x86 E8, x86 E8/E9 and ARM. Decoding is resumable block by block, and the
  packed bytes are taken as the blocks need them: first to the end of the 1 MiB block `io` caches around the
  member's start, then in pieces of 2, 4 and 8 MiB.
- **CRC-32.** A member unpacked to its end is compared with the CRC-32 of its header and raises when it
  differs. A member read in part (the tags at open, the pages up to a crop) cannot be checked.
- **Refused**, with the reason, at open: a RAR 4 archive (`Rar!\x1a\x07\x00`), an archive that is one volume
  of several, encrypted headers; and for the chosen member: a solid archive, encryption, compression version 1
  (RAR 7 dictionaries), an unknown unpacked size. Other members may be any of these.

## Known limits

- Time: the unpacker is pure Python, about 6 MB of output a second on LZW-compressed image pages (1.6 s for a
  9.7 MB stack), far faster on masks (0.02 s for 110 kB).
- Memory: the packed and unpacked bytes of one member (twice the unpacked size while a filter is undone), not a
  sliding window: a member of several GB will not fit.
- One member per array, and no check between arrays: that a mask belongs to a raw is the binding's statement.
- A host that does not serve ranges is not read (`io.open` raises); `tiff-rar5-glob-krokicki-133` fetches the
  archive whole.
- A damaged header stops the listing with its place; damaged packed data raises from the unpacker, or as a
  CRC-32 error at the member's end.
- Tested on real data: non-solid archives written by WinRAR with method 3 (dictionaries of 512 KiB, 2 MiB and
  16 MiB), in which no filter occurs. All 852 members of `mask.rar` and of `swc.rar` unpack to their CRC-32, and
  so do the three image members read whole (`0000-31_37_18-2_1_0` and the two bound). Stored members, the walk without a quick-open record and the TIFF variants
  this dataset does not have (ImageJ stack with calibration, deflate, float32, one page, counted pages; the
  refusals) were read from archives of stored members written for the test. The filters are those of
  `tiff-rar5-glob-krokicki-133`, which met the delta filter in its archives; a defect there would show as a
  CRC-32 error on a member read to its end.
- OME-XML and other calibration than the resolution tags and ImageJ's `spacing` are not read.
- SWC skeletons (the record's `swc.rar`) are not read: this snippet reads TIFF stacks.

## Example

`examples/zenodo-15372438-fmost-axon-skeleton-volumes.yaml`: fMOST blocks of single-neuron axons (Zenodo
15372438). `images.rar` (6,094,400,208 bytes) and `mask.rar` (130,793,014 bytes), both RAR 5, not solid,
method 3, hold `images/<stem>.tif` and `mask/<stem>.tif` for the same 852 stems.

| array | member | layout |
|---|---|---|
| raw 0 | `images/0006-36_23_14-0_0_0.tif` (7,124,598 bytes packed) | `zyx` (192, 192, 192) uint16, LZW pages |
| raw 1 | `images/0013-12_23_21-0_1_0.tif` (6,669,740 bytes packed) | `zyx` (192, 192, 192) uint16 |
| labels | `mask/<the same stem>.tif` | `zyx` (192, 192, 192) uint8, the raw's grid |

- The masks are soft: 0 for background, 1 to about 250 in a band around each axon, highest on the centre line.
  The binding binds them as `binary` (nonzero is foreground); the snippet returns the stored values.
- All 852 masks are (192, 192, 192) uint8. 195 have labelled voxels in every plane, as the two bound here; the
  record's example block `0000-31_37_18-2_1_0` has them in 12 planes only, so it is not the one bound.
- The files state no voxel size (resolution 1/1, no unit).
- `harness smoke`: ok, shapes (192, 192, 192) for the four arrays, 9,234,694 bytes fetched. `harness crop --n 4`:
  4 crops, none rejected, 15,526,150 bytes fetched; in the overlays the label follows the bright fibres.

Every plane of the first image block and its mask, read whole, by single planes and by strided regions, was
compared with `tifffile.imread` of the member unpacked to a file whose CRC-32 equals the archive's: equal.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
