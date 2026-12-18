# tiff-stack-rar5-member-i707

Reads **one TIFF stack that is a member of a RAR 5 archive** as one volume: a grey page per z plane, `zyx`. The
archive is read by range requests: the member is found from the archive's headers and only its own packed bytes
are taken, so one volume of a multi-GB archive costs that volume.

No dependency on the allowlist reads RAR and a snippet may not run `unrar`, so the snippet carries its own RAR 5
reader. It is the reader of `tiff-stack-rar5-member-krokicki-199`, and this snippet exists for what that one does
not do on an archive of many large volumes (EMNeuron, issue #707):

| | `tiff-stack-rar5-member-krokicki-199` | this snippet |
|---|---|---|
| a member in a folder named `AxonEM[H]-atum` | `member` is a glob, `[H]` a character class: the name the error lists matches nothing | an exact name is taken first, as written |
| a label stack stored as float32 | float array, which the harness refuses as a label | `dtype` presents it as checked integers |
| a plane of an uncompressed stack | the tags of every page but the first lie behind the pixels, so the first read unpacks the whole member | read at its place; the member is unpacked as far as the last row asked for |
| memory | every array keeps its member, and the filters are undone on a copy (2.6 GB peak for one 484 MB label stack) | the unpacked bytes of all arrays together stay under 2 GiB; a member costs its size once |

## Params

- **`member`** (required): the member's full name as the archive has it, e.g. `labeled/AxonEM[H]-atum/0.tif`.
  An exact name wins, whatever characters it has. Only a value that is no member's name and contains `*`, `?`
  or `[` is a glob (`fnmatch`, case-sensitive, `*` also crosses `/`), and exactly one member must match it.
  `urls` holds one url, the archive's plain url; `<url>::<member>` is refused, since the harness reads that form
  as a zip member. **How to choose it:** bind any name. When `member` is missing, matches nothing or matches
  several members, the error lists the archive's files folder by folder (up to 80 names a folder); copy a name
  from it. `harness list` and `harness describe` do not read RAR and are not needed.
- **`dtype`** (optional): `uint8`, `uint16` or `uint32`. The stack holds whole, non-negative numbers in another
  type (label ids written as float32) and the array has this type. Every read checks the rows it takes: a value
  that is not whole, is negative, NaN or infinite, or does not fit raises with the values' range and the smallest
  type that holds them. Nothing is rounded, clipped or wrapped. **How to choose it:** bind a label without it;
  `harness smoke` then names the dtype (`label 0: dtype float32 is not an integer type`). Set `uint32`, or the
  smallest type the error of a too-small choice names. Leave it out for raws and for integer labels.

One member is one array. Each further volume is a further entry of the binding's `raw`, and its mask a further
label with `pairs_with`; the snippet compares nothing between arrays. A binding may name as many members as it
likes: an array that is not being read holds no unpacked bytes once others need the room.

## What it reads

- **Files.** A TIFF whose pages are grey (one sample a pixel, not palette), all of one shape and dtype, each
  page one z plane: what `tifffile.imwrite` makes of a 3D array, or an ImageJ stack of slices, either byte
  order. The number of planes is taken from the first page where it says it (tifffile's `{"shape": [...]}`
  description, ImageJ's `images=`), else the pages are counted, which unpacks the member to its end at open.
  Refused at open, with the file's layout: RGB or palette pages, a described shape of more than three
  dimensions, an ImageJ hyperstack (channels or frames), a member that is not a TIFF.
- **Axes.** `zyx`, z being the page index; a member of one page is `yx`.
- **Values** are the stored samples in the file's dtype (native byte order), or with `dtype` the same numbers
  in that type.
- **Voxel size.** `x` and `y` from `XResolution` / `YResolution` in the unit ImageJ's description states
  (`unit=nm`, µm, mm, ...), or in centimetres when `ResolutionUnit` is centimetre, and `z` from ImageJ's
  `spacing`. Pixels per inch and files without a unit give `None`.
- **Where a plane is.** When the first page states the number of planes and is uncompressed (strips one behind
  the other), plane k starts `k * height * width * itemsize` bytes behind the first page's pixels. That is
  ImageJ's layout, and what tifffile writes for the shape it describes; both put the other pages' tags behind
  the pixels. A read takes the rows it is asked for from that place. When a member has been unpacked to its end,
  the place each later page's tags give is compared with it, and a difference raises. Any other stack
  (compressed pages, counted pages, a stored member) is read page by page from each page's own tags; a
  compressed page is decoded whole by tifffile.
- **Access.** `file` for a compressed member: RAR data can only be unpacked from a member's first byte, so a
  region costs the member up to the last row asked for, bytes and time, and no more. What is unpacked is kept,
  so the next crop of the same member continues from there. `plane` for a stored member of uncompressed pages,
  whose rows are read in place by range. Open unpacks as far as the first page's tags.

## The RAR 5 reader

- **Container.** The signature, then headers with a CRC-32 each (checked): main, file, service, end. The main
  header's locator record says where the quick-open record is, which WinRAR writes at the archive's end with
  copies of the file headers; the snippet takes the copies and reads at its place only a header the record
  leaves out. An archive without the record is walked header by header. No packed data is read to list an
  archive.
- **Compressed members** (methods 1 to 5, compression version 0, any dictionary size): blocks with a
  checksummed header, Huffman code lengths coded by a 20-symbol code, the four Huffman tables, matches with the
  four last distances, and the filters delta, x86 E8, x86 E8/E9 and ARM. Decoding is resumable block by block.
  The LZ output is kept only as far back as the member's dictionary reaches (at least 4 MiB); each filter block
  is undone once, when it is whole, and the result appended to the member's bytes.
- **CRC-32.** Computed as the bytes are produced. A member unpacked to its end is compared with the CRC-32 of
  its header and raises when it differs. A member read in part cannot be checked.
- **Memory.** Unpacked and packed bytes are kept for the members read last, 2 GiB over all arrays of the
  process; beyond that the member read longest ago is dropped and unpacked again from its start if it is read
  again (its packed bytes are in `io`'s cache then). One member larger than the limit is still kept whole.
- **Refused**, with the reason, at open: a RAR 4 archive, an archive that is one volume of several, encrypted
  headers; and for the chosen member: a solid archive, encryption, compression version 1 (RAR 7), an unknown
  unpacked size.

## Known limits

- Time: the unpacker is pure Python, about 4 MB of output a second on EM image data (25 s for a 100 MB stack,
  read to its end) and 50 to 100 MB a second on label stacks.
- A member of several GB is held whole in memory once read to its end.
- One member per array, and no check between arrays: that a mask belongs to a raw is the binding's statement.
- A host that does not serve ranges is not read (`io.open` raises).
- OME-XML and other calibration than the resolution tags and ImageJ's `spacing` are not read.
- Stored members, counted pages, compressed (LZW) pages, strips, a single page and the refusals were tested on
  archives of stored members written for the test, not met in real data. The x86 and ARM filters did not occur.

## Example

`examples/hf-yanchaoz-emneuron-multispecies-vem-neurons.yaml`: EMNeuron (HuggingFace `yanchaoz/EMNeuron`), volume
EM blocks of several species with neuron instance masks. `labeled.rar` (2,345,568,740 bytes, 152 members) holds
`labeled/<sub-dataset>/N.tif` with `N_MaskIns.tif`; `valid.rar` (593 MB, 31 members) holds `raw.tif`, `label.tif`
and for some `label_0.tif` per folder. Both are RAR 5, not solid, method 3, with the delta filter on most
members. The binding names 13 of the 89 pairs, one per sub-dataset:

| arrays | member | layout |
|---|---|---|
| raw 0, label 0 | `labeled/AxonEM[H]-atum/0` | (50, 512, 512) uint8, ids uint8 |
| raw 3, label 3 | `labeled/Fib-25-fib/0` | (520, 520, 520) uint8 (ImageJ, big endian), ids float32 read as uint32 |
| raw 6, label 6 | `labeled/Kasthuri-atum/1` | (100, 1024, 1024) uint8, 6 x 6 x 30 nm, ids uint16 |
| raw 9, label 9 | `labeled/Mira-scn/1` | (40, 990, 990) uint8, ids uint32 |
| raw 12, label 12 | `valid/OutofDistribution/Microns[B]` | (72, 512, 512) uint8, ids uint16 |

and eight more of the same kind. What the files are, over all 183 members: 100 uint8, 26 uint16, 38 uint32 and
8 float32 stacks (the Fib-25 masks and the FIB25 validation labels, whole numbers throughout); 19 written by
ImageJ (some big endian), the others by tifffile; all uncompressed, one strip a page, shapes from
(49, 512, 512) to (520, 520, 520). Only `labeled/Kasthuri-atum/1.tif` states a voxel size.

- **Every member of both archives** was read whole through the snippet, which unpacks it to the CRC-32 of its
  header and compares the later pages' tags with the places read, and compared with `tifffile.imread` of the
  unpacked bytes; a middle plane crop read before the rest, strided and reversed regions were compared too.
  All 183 are equal. Reading the 152 members of `labeled.rar` in one process peaked at 2,046 MB kept.
- A crop of the middle plane of an uncompressed stack unpacks half the member (6 MB of 13 MB for
  `AxonEM[H]-atum/0.tif`), where the first read of `tiff-stack-rar5-member-krokicki-199` unpacks all of it.
- `harness smoke`: ok, 13 raws and 13 labels of equal shapes, 5 s. `harness crop --n 4`: 4 crops, none rejected,
  90,159,357 bytes fetched, 25 s; in the overlays the label borders follow the membranes.
- `labeled/AxonEM[M]-sstem/0_MaskIns.tif` is the value 1 everywhere, and masks 1 and 3 of that folder hold 10
  and 4 ids: bind other volumes of it.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
