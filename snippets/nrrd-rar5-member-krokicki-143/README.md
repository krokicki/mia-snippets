# nrrd-rar5-member-krokicki-143

One 3D NRRD volume that is a member of a RAR 5.0 archive, returned as `zyx` in the values the file stores
(machine byte order). Written for `BrainDataset.rar` of Zenodo record 5794373 (issue #143): confocal ant brains
as gzip NRRD, most stored in the RAR as they are, and their label volumes, which the RAR compresses.

## What it reads

- **The archive**, by range requests on its plain url; it is never fetched whole. The member table comes from
  the archive's *quick open record* (copies of all headers at the archive's end, which the main header points
  to) in one read. The copies are used only when they account for every byte between the main header and the
  record; otherwise, or when the archive has no such record, the block headers are walked from the start, one
  read per member. Every header is checked against its CRC32.
- **A stored member** (RAR method 0) in place.
- **A compressed member** (RAR 5.0 methods 1 to 5), unpacked by a decoder in `snippet.py`: no library on the
  allowlist reads RAR. It implements the RAR 5.0 LZ stream (Huffman tables, matches, repeated distances) and
  the delta filter.
- **The NRRD**: `dimension: 3`, `sizes: nx ny nz`, types `int8` to `uint32`, `float`, `double`, either endian,
  encoding `raw` or `gzip`, data attached after the header. Shape is `(nz, ny, nx)`.
- **Voxel size** from `space directions` (the length of each axis's vector) or `spacings`, only when
  `space units` / `units` names nm, microns or mm for all three axes; otherwise `None`. The label volumes of the
  dataset above state `"pixel"` as their unit, so they report `None` although their directions equal the raw's.

`open_array` reads the member table and the member's NRRD header: the first 64 KiB of a stored member, or of a
compressed member's data, unpacked as far as they go. `read` then depends on the file (`access`):

| member | NRRD encoding | access | what a read costs |
|---|---|---|---|
| stored | raw | `plane` | the rows asked for of each plane asked for, by range |
| stored | gzip | `file` | the member, inflated once and kept |
| compressed | raw or gzip | `file` | the member, unpacked (and inflated) once and kept |

A member read whole is checked against the size and the CRC32 its RAR header states, so a decoding error
cannot pass as data. Rows read by range (stored, raw) are not checked: a CRC needs the whole member.

## Params

- `member` (required): the member's full name in the archive, e.g. `BrainDataset/Po2f-13/Po2f-13.nrrd`.
  One member is one array; there is no glob, because the volumes of one archive differ in shape. A binding
  lists one raw and one label entry per volume and pairs them with `pairs_with`.

  How to choose it: leave `member` out (or give any name) and run `harness smoke`; the error lists every
  `.nrrd` member the archive holds (all its members when none ends in `.nrrd`). Nothing else is needed:
  `harness list` and `harness describe` do not read RAR.

`urls` is the archive's one plain url. `<url>::<member>` is refused: that form is a zip member address, which
the harness would look up in a zip directory.

## What it does not tell you

- **Class names.** NRRD label volumes written by Fiji or Amira carry values only. The binding's author reads the
  ids from the data (`harness describe --binding`) and the names from the dataset's documents.
- **Whether a label lies on its raw.** Each array is the stored index grid; `space origin` and the directions'
  orientation are not applied. `harness smoke` compares the shapes.

## Limits

- RAR 5.0 only (signature `Rar!\x1a\x07\x01\x00`). RAR 4 and older archives, encrypted headers or members,
  members split over volumes, solid members and the RAR 7 algorithm (version 1, dictionaries over 4 GiB) raise
  an error that says which it is.
- The x86 (E8, E8/E9) and ARM filters, which RAR applies to executable code, are not undone: a member that
  uses one raises. The delta filter is undone.
- The decoder is pure Python: about 10 s for a 25 MB compressed member (measured on `Pr1c-6.nrrd`), well under
  a second for the label volumes here (60 to 140 KB packed). A member whose RAR header has no CRC32 (archives
  made with BLAKE2 only) is checked for its size alone.
- A whole volume is held in memory once read (`file` access): 60 MB for a 84 x 593 x 600 uint16 volume.
- NRRD with a detached data file, `line skip` / `byte skip`, other encodings (`bzip2`, `ascii`, `hex`), a
  dimension other than 3 or a non-spatial axis raise.
- The `.tif` members of the dataset above are not read by this snippet; each brain's `.nrrd` holds the same
  volume.

## Tested on

`zenodo-5794373-pheidole-ant-brain-confocal-labels`: the 19 brains' `<brain>.nrrd` (17 stored, 2
RAR-compressed) with their `<brain>_DGG_labels.nrrd` (all RAR-compressed). Beyond the binding, every one of the
63 compressed `.nrrd` members of the archive was unpacked and matched its CRC32 (four of them use the delta
filter), and the quick open record gave the same 133 members at the same offsets as the walk over all headers.
