# ome-zarr3-split-zip-krokicki-377

Reads one resolution level of an **OME-Zarr 0.5** image (NGFF `multiscales` on **Zarr v3**, `zarr.json`) whose
store is packed in a **split zip**: one archive cut into several files, as `zip -s` (Info-ZIP) writes it,
`<name>.z01`, `<name>.z02`, … and, last, `<name>.zip`. Python's `zipfile`, and with it `harness list` and every
`<zip>::<member>` url, refuses such an archive (`zipfiles that span multiple disks are not supported`), and no
single part is a zip on its own. This snippet reads the archive's directory itself and then only the members a
read needs, by range, from the parts that hold them. No part is fetched whole.

- **URLs.** The last part, `<name>.zip`: the one that ends with the central directory. The other parts are
  found beside it by their names, `<name>.z01` for the first, `<name>.z02`, … (`.z100` after `.z99`). They may be
  listed in the binding as well, in any order; then each part is a file of the binding, `crop.json` records the
  validators of the ones that were read, and `harness fetch` knows them. A url that is none of the archive's
  parts raises, naming the parts. An ordinary zip of one part is read the same way.
- **The split zip.** The end-of-central-directory record is looked for in the last 64 KiB of the last part, the
  zip64 locator and record with it (an archive this large has them), then the central directory, wherever it
  starts. A directory entry names the part ("disk") its member starts in and the offset of its local header in
  that part. The member's bytes follow the header and **run on from the end of one part into the next**; a read
  that crosses the cut takes its first bytes from one part and the rest from the start of the next. The local
  header is read once per member and must carry the member's name: parts that do not belong together raise
  instead of returning other bytes. A part the server does not have raises `FileNotFoundError` with its number
  and the names expected.
- **Members.** Metadata documents and unsharded chunks are read whole, stored or deflated, and checked against
  the directory's size and CRC-32. A shard is read by ranges (its index, then inner chunks) and so must be
  **stored** in the zip, as zarr stores usually are; a deflated shard raises. Encrypted members and other
  compression methods raise. A chunk or shard the directory does not list was never written and reads as
  `fill_value`, as does an inner chunk its shard's index marks as missing. Other members (a leftover
  `….partial` file) are ignored.
- **Image.** The image group is the zip's root, or the directory `params.group` names. Its
  `attributes.ome.multiscales[0]` names the level arrays, their axes and scales; `params.level` picks one.
- **Axes.** The multiscale's `axes`: distinct names from `t c z y x` that include `y` and `x`, in any stored
  order. **The opened array has them in the order c, z, y, x**, whatever the store's order: a store that keeps
  x, y, z (the example's) opens as `zyx`, and `read` returns blocks in that order. This is a transposition of
  what is stored, nothing is resampled. A `t` axis of length 1 is dropped; a longer one needs `params.t`. A level
  whose `dimension_names` are the same names in another order than the group's axes raises.
- **Voxel size.** The level's `coordinateTransformations` `scale` (times the multiscale's own, if any), in nm by
  each spatial axis's `unit` (`angstrom`, `nanometer`, `micrometer`, `millimeter`, `centimeter`, `meter`).
  `None` when a scale is missing or not positive or a spatial axis has no unit from that list. Translations are
  ignored.
- **Level array.** `zarr_format: 3`, `node_type: array`; `data_type` `bool`, `int8`–`int64`, `uint8`–`uint64` or
  `float16`–`float64`; a `regular` chunk grid; `chunk_key_encoding` `default` or `v2` with separator `/` or `.`;
  `fill_value` a number or boolean, or for floats `"NaN"`, `"Infinity"`, `"-Infinity"` or a hex string of the
  bits; no storage transformers. Anything else raises at open.
- **Codecs.** A plain chain, `[transpose …] bytes [blosc | gzip | zstd | crc32c …]`, or a single
  `sharding_indexed` whose inner `codecs` are such a chain, with `index_codecs` `[bytes]` or `[bytes, crc32c]`
  and the index at the `end` or the `start`. A `crc32c` checksum is verified, on the shard index and on chunks.
  Any other codec, sharding with other codecs around it, and nested sharding raise at open, naming the codec.
- **Access.** `chunk`; `plane` when one chunk (an inner chunk, when sharded) spans the whole y-x plane.
  `open_array` reads the directory and the group's and the level's `zarr.json`. `read` decodes the chunks under
  its region, each whole, as the format requires, and keeps up to 256 MiB of decoded chunks per array. Of a
  shard it reads the local header (once), the index (once) and then each inner chunk needed, as the byte range
  the index gives.

## Params

All optional; a binding gives a reason for each one it sets. None needs `harness describe` or `harness list`
(neither reads a split zip): a value that does not fit raises an error that lists what the archive has, and
`harness smoke` shows it.

- `level`: 0-based index into the multiscale's `datasets`. Default 0, the first listed, which is full
  resolution. Another level is another array with its own shape and scale; a label must be bound at the level of
  its raw. To see the levels, bind any index the image cannot have (`level: 99`): the error lists each level's
  path and `coordinateTransformations`, e.g. `0: path '0', coordinateTransformations [{"type": "scale", "scale":
  [7.72, 7.72, 7.72]}, …]; 1: path '1', … [15.44, …`; choose the one whose scale is the resolution wanted.
- `group`: the directory of the zip that is the image group, e.g. `X.ome.zarr` when the archive was made from
  the directory above the store (`…/zarr.json` at its end is accepted). Unset when the group's `zarr.json` is
  at the zip's root. To see what the archive holds, bind a name it cannot have (`group: "?"`), or leave it unset
  when the root is no image: the error lists every directory of the zip that holds a `zarr.json` (`'' (the zip's
  root), '0', '1', …`); the image group is the one above the level arrays.
- `t`: 0-based timepoint. **Required when the image has more than one timepoint** (the harness has no time
  axis; the error says how many there are); an error when the image has no `t` axis.
- `c`: 0-based channel; the array then has no `c` axis. Without it the `c` axis stays, and the harness draws
  each crop from one channel. To see the channels, bind an index the image cannot have (`c: 999`): the error
  lists every index with the name the image gives it (`omero.channels[].label`), when there is one per channel.

## Known limits

- **Part names are Info-ZIP's.** `<name>.zNN` beside `<name>.zip`. An archive cut into `<name>.zip.001`, … by
  7-Zip or `split` is a byte-split of an ordinary zip with other names and other directory entries; it is not
  read.
- **Ranges are fetched in `io`'s 1 MiB blocks**, so a member's 30-byte local header, a shard index and a small
  inner chunk each cost up to 1 MiB of the part around them. The example's level 4: about 1 MiB for the
  directory, 1 MiB per metadata document, 2 MiB per shard touched and 1–3 MiB per 128³ inner chunk.
- **A read decodes whole inner chunks.** In the example an inner chunk is 128³ uint16 (4 MiB decoded); a
  256 × 256 box on one z plane decodes 4 to 9 of them.
- **A deflated shard is not read**, because no byte range of a deflated member can be had without inflating it
  from its start. Unsharded chunks may be deflated.
- **`harness fetch` cannot stage this dataset as bound**: a binding's urls are fetched whole, and each part of
  the example is 256 GiB. Reads by range need the hosts.
- A member is read whole only up to 4 GiB, a central directory only up to 256 MiB; more raises.
- CRC-32C is computed in Python (no allowed dependency has it): unnoticeable on a shard index (8 KiB in the
  example), about 0.1 s per MiB on chunks whose own codec chain ends in `crc32c`.
- One timepoint per array; no z plane param; one level per array; the first multiscale only; no `labels/` group
  discovery, no plates or wells; no variable-length or complex data types; no `lz4`/`bz2`/`lzma` codecs outside
  blosc. OME-Zarr 0.4 and earlier (Zarr v2, `.zattrs`) are not read; the error says so when the zip holds one.
- **Orientation is the store's.** The array is the stored one with its axes reordered to z, y, x; a label kept in
  another orientation (a NIfTI whose first voxel axis is this image's z) is not made to agree by this reader.

## Example

`examples/s-biad1939-ebb-human-brain-hipct.yaml`: the HiP-CT volume of a whole human brain (BioImage Archive
S-BIAD1939) on `ftp.ebi.ac.uk`, `sub-01_ses-01_sample-brain_XPCT.ome.zarr` zipped without compression and split
into `.z01`–`.z08` of 256 GiB each and a `.zip` of 244 GiB, 2.46 TB together. The `.zip` ends with a zip64
directory of 4944 entries (453 KiB), all stored. The image group is at the zip's root: 9 levels, axes x, y, z in
micrometer, level 0 18709 × 18709 × 21517 uint16 at 7.72 µm, each level in 1024³ shards of 128³ inner chunks
(bytes, blosc zstd with shuffle; index bytes + crc32c at the end), `fill_value` 0 outside the brain, where shards
and inner chunks were never written. Levels 3 to 7 lie in `.z01`, level 8 in `.zip`; levels 0 to 2 are spread
over all nine parts, and eight shards cross from one part into the next. The binding has the two levels the
record's whole-brain labels were made at: level 4 (123.52 µm, opens as `zyx` 1345 × 1170 × 1170) and level 6
(494.08 µm, `zyx` 337 × 293 × 293). It binds no labels; its `reasons` say why (the label files are one voxel
shorter than the levels and need a reader that places them).

Tested on that data:

- `harness smoke`: ok, 5.4 MB fetched (the directory, three metadata documents and the first shard's header and
  index; the patch at the origin of plane 0 is outside the brain and reads as fill at no further request).
- `harness crop --n 4`: 4 crops of level 4 (z 361, 744, 952, 1132), none rejected, 57.8 MB fetched;
  `crop.json` records the validators of `.z01` and `.zip`, the two parts read. The volume is masked: outside
  the brain it is 0 and tissue is 14300–14480, so a crop that holds both is stretched over that whole range
  and its tissue looks flat. That is the data's range, which a reader does not change.
- Levels 8, 6 and 4 read through the snippet: a whole z plane of level 6 (z 168, 293 × 293, nine inner chunks)
  shows one coronal-looking section of the two hemispheres with cortex, white matter and deep nuclei, without a
  seam between chunks; tissue values are about 14300–14460, background 0.
- **A member that crosses parts.** Level 1's shard `1/c/4/4/6` (753 MB) has its local header at byte
  274,415,460,507 of `.z01`, and `.z01` ends 462,446,370 bytes into its data. Its index, the member's last
  8196 bytes, is read from `.z02` and its crc32c matches. The inner chunk [3, 3, 6] occupies bytes
  461,000,154–462,488,029 of the member, so its first 1.45 MB come from the end of `.z01` and its last 42 KB
  from the start of `.z02`; it decodes to a 128³ block of tissue (14327–14500) that continues its neighbours
  along x (which lie wholly in one part) with the same voxel-to-voxel difference as inside the blocks.

Stores written by zarr-python 3.4, zipped by Info-ZIP `zip -s 64k` into 4 to 30 parts and served by the
harness's range server covered the rest, each compared with zarr-python's read of the same store voxel for
voxel: an x, y, z image of two sharded levels (members crossing parts, an unwritten shard and inner chunk with a
non-zero fill, stepped and reversed slices, a leftover `.partial` member); a c, z, y, x image of unsharded gzip
chunks with `transpose` and big-endian bytes inside a directory of a **deflated** split zip (`group`, `c`); an
ordinary one-part zip; all parts listed as urls; that an open asks for at most the directory and two documents
and a small read for few of the parts; and the errors: a missing part (404), a part swapped for another, a url
that is not the last part or no part at all, a file that is no zip, a deflated shard, and `level`, `group` and
`c` that do not fit, with the choices listed.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it).
