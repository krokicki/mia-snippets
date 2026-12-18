# ome-zarr3-targz-array-i687

Reads one level array of an OME-Zarr 0.5 image (Zarr v3: `zarr.json`, chunk members `c/<z>/<y>/<x>`) whose store
is **the members of a gzip-compressed tar** (`<name>.zarr.tar.gz`) at one URL. Written for issue 687 (VoDaSuRe on
Hugging Face: 24 archives of 1.6 to 55 GB, each `<name>.zarr/{HR,LR,REG}/<level>`), where the catalog reads
Zarr v3 from a zip or a directory, a plain tar of Zarr v2, and N5 from a tar.gz, but not this.

- **URL.** Exactly one: the `.tar.gz` (or `.tgz`) archive itself. The array inside it is named by `params.array`,
  not in the URL. No globs: one array per binding entry.
- **The archive is staged whole, once.** A tar.gz has no index and cannot be read by range, and the `zarr.json`
  documents (shape, data type, codecs, axes) lie anywhere in it: in the archive this was written for each
  array's `zarr.json` is behind that array's chunks, the first at member 29 of 965 and the last the archive's
  last member. Opening an array therefore needs every byte of the archive, so the snippet takes it with
  `io.fetch`: one whole file in the dataset cache, the same file `harness fetch` and the prefetch of
  `harness stage` put there, at no bytes once it is cached. **A job whose byte cap is below the archive's size
  cannot open the array**: `io` refuses the fetch before a byte is asked for (`BudgetExceeded`).
- **One pass per process.** The first array opened on an archive inflates it once, front to back (7.7 s for the
  1.62 GB example from local disk; about 4 to 5 minutes are to be expected for 55 GB), and keeps no pixel:
  only each regular member's offset and size in the inflated stream, the `zarr.json` members, and a copy of the
  inflater's state every 1 MiB of compressed bytes, or less often in an archive over 4 GiB so that there are at
  most 4096 of them (about 40 KB each: 57 MB for the example's 1548, some 160 MB at most). The index is kept for
  the process and shared by every array on the same URL, so a binding that lists the archive once per array
  pays one pass.
- **Access.** `chunk`. `read` takes the chunks its region touches and nothing else. A chunk member is read by
  resuming the kept state before it and inflating up to the next kept state; up to 64 MiB of such inflated
  stretches are held, so chunks that lie together in the archive (those of one `c/<z>/<y>/` directory) are
  inflated once. A chunk is then decoded whole, and up to 256 MiB of decoded chunks are kept per array. In the
  example a 256×256 box of 1 or 32 planes costs up to 0.3 s in `HR/0` and `LR/0` (chunks of 160³, up to 8 MB
  each; 0.05 to 0.09 s in the median) and up to 0.05 s in `REG/0` (chunks of 40³).
- **Array metadata** (`<array>/zarr.json`): `zarr_format` 3, `node_type` `array`, a `regular` chunk grid,
  `data_type` bool, (u)int8–64 or float16–64, `chunk_key_encoding` `default` or `v2` with either separator, no
  storage transformers. `codecs` is `bytes` (either endian; the array reports the native one), then at most one
  of `blosc`, `zstd`, `gzip`, then at most `crc32c` (skipped over, not checked); or one `sharding_indexed` with
  such inner `codecs`, `index_codecs` `bytes` with or without `crc32c` (verified) and `index_location` `end` or
  `start`: of a shard only the index and the inner chunks a region needs are taken from the member. Anything
  else (`transpose`, nested sharding, other compressors) raises at open, naming what was found.
- **Missing chunks.** A chunk the archive has no member for, and an inner chunk a shard's index marks absent,
  were never written and read as `fill_value` (a number, or `NaN`/`Infinity`/`-Infinity`). In the example about
  half of `HR/0` and `REG/0` is such chunks: the air around the bone, stored as nothing and read as 0.
- **Axes and voxel size** come from the group one directory up (`<group>/zarr.json`,
  `attributes.ome.multiscales`; the unprefixed `attributes.multiscales` is read too): the entry whose `datasets`
  list the array's directory name gives the `axes` (names from `t c z y x`, case-insensitive, distinct, one per
  dimension, with `y` and `x`) and the dataset's `scale` (times the multiscale's own, if it has one), converted
  to nm by each space axis's `unit` (`picometer` … `meter`). **`voxel_size_nm` is `None` when a scale or a unit
  is missing**, as in the example, whose axes name no unit (`scale` `[1, 1, 1]` is a ratio in voxels there).
  `translation` is not read. When no group lists the array, its own `dimension_names` are the axes, if they are
  such names, and there is no voxel size.
- **Time.** An `Array` has no time axis. A `t` axis of one entry is left out; an array with more timepoints
  raises (this snippet has no param to pick one).
- **Tar and gzip.** ustar, GNU (long names) and pax (`path`, `size`) headers; `./` prefixes are ignored when
  names are compared; a gzip file of several gzip members and zero padding behind the last are read. Links are
  not followed: a chunk that is a tar link reads as unwritten.

## Params

- `array` (optional str): the array's directory in the archive, as the members name it, e.g.
  `Femur_01_80kV_ome.zarr/HR/0` (store directory, image group, level; level `0` is full resolution). The
  array's `zarr.json` member (`…/HR/0/zarr.json`) names the same array.

  **How it is chosen:** it needs no other tool. Bind the archive with no `array` (or a wrong one) and run
  `harness smoke`: open raises an error that lists every array of the archive with its shape and data type,

  ```
  … holds 9 Zarr v3 arrays; set params.array to one of: 'Femur_01_80kV_ome.zarr/HR/0' (shape [960, 1440, 1600],
  uint16); 'Femur_01_80kV_ome.zarr/HR/1' (shape [480, 720, 800], uint16); … 'Femur_01_80kV_ome.zarr/REG/1'
  (shape [120, 180, 200], uint16)
  ```

  and a group or a name that is no node says so before the same list (`params.array '…/HR' is a Zarr v3
  'group', not an array in …`). It may be left out when the archive holds exactly one array. That first smoke
  already costs the archive's bytes; the cache keeps them for the next.

## Known limits

- **Every job pays for the whole archive once**, in bytes (unless the dataset cache already holds it) and in
  the pass over it, even to read one chunk. Nothing smaller is possible while a `zarr.json` is not known to lie
  before the chunks; no param stands in for it, because the shape, data type and codecs it gives could not be
  checked. Of the dataset's 24 archives only the four femurs (1.6 to 2.3 GB) fit a 5 GB job; the others are
  5.45 to 55.3 GB.
- The index lives in the process's memory; a second harness command makes the pass again (from the staged file).
- A stretch between two kept inflater states is held inflated: an archive that gzip shrinks very much (long runs
  of one value in uncompressed chunks) takes memory in proportion. The example's stream is 1.08 times its
  compressed size, as its chunks are blosc-compressed already.
- One array, all of its channels, no timepoint choice, no pyramid (the param names the level), and the group
  that describes the array must be its parent directory. Plate and well groups are not walked.
- Zarr v3 only (a `.zarray` store is reported as Zarr v2 and not read), no `transpose` or other array-to-array
  codecs, no variable chunk grids, no structured, string or complex types; consolidated metadata is not needed
  or read. A chunk's `crc32c` is not checked.
- A plain `.tar`, a `.tar.bz2`/`.tar.zst` or a zip of a Zarr v3 store is not read (the error names what the
  file starts with).

## Example

`examples/hf-vodasure-microct-paired-sr.yaml`: `ome/test/Femur_01_80kV_ome.zarr.tar.gz` of
`AugustHoeg/VoDaSuRe` on Hugging Face (`resolve/main` redirects to `us.aws.cdn.hf.co`), 1,622,281,565 bytes, the
smallest of the dataset's archives: a lab micro-CT of a human femur head. It holds 965 members (764 files),
1.75 GB inflated: nine arrays, all `zyx` uint16 with little-endian `bytes` + `blosc` (lz4, bitshuffle) chunks of
160³ (`REG`: 40³) and fill value 0, under three image groups whose multiscales name the axes `z, y, x` without
units:

| group | levels (shape) | what |
|---|---|---|
| `HR` | `0` 960×1440×1600, `1` 480×720×800, `2` 240×360×400, `3` 120×180×200 | high-resolution scan |
| `REG` | `0` 240×360×400, `1` 120×180×200 | low-resolution scan registered to HR (4 HR voxels per voxel here) |
| `LR` | `0` 600×600×600, `1` 300×300×300, `2` 150×150×150 | low-resolution scan, unregistered |

The binding reads `HR/0`, `REG/0` and `LR/0` as three raws from one pass. The record's layout names `LR/0-3`;
this archive has no `LR/3`.

What was checked, beyond `harness smoke` (17 s and 1,622,281,565 bytes from an empty cache; 9 s and 0 bytes
from the cached archive) and `harness crop --n 4` (10 s, 4 crops, 3 draws rejected for content: the air around
the bone):

- **Equal to zarr-python.** The archive was extracted and each of the nine arrays opened with zarr-python 3.4:
  shape and dtype agree, and six random boxes (256×256, 1 to 39 planes), the middle plane and a stepped and
  reversed selection of each array, and the whole of `HR/2`, `LR/1` and `REG/0`, are identical to what the
  snippet reads from the archive.
- **The pixels are the sample.** Middle `z` and `y` planes of `HR/0`, `REG/0` and `LR/0` show one femur head
  with its trabecular bone, continuous across chunk borders; `REG/0` shows the same sections as `HR/0`, blurred,
  and `LR/0` the same bone in another orientation with the air around it not masked. 51% of the middle plane of
  `HR/0` and of `REG/0` is 0 (unwritten chunks and masked air), none of `LR/0`.
- **Other layouts and the errors**, against stores written by zarr-python 3 and packed here, over a local range
  server (47 cases): blosc (lz4 bitshuffle, zstd shuffle), `zstd`, `gzip`, uncompressed, big-endian and `crc32c`
  chunks and shards with blosc and zstd inner chunks, for uint16, float32 and uint8; `v2` and `.` chunk keys;
  ustar, GNU and pax archives, long member names, a `./` prefix, `zarr.json` members first and last, a gzip file
  of two and three members, zero padding behind the stream; members that cross kept inflater states;
  unwritten chunks and absent inner chunks with a `NaN` and a nonzero fill; `tczyx` with one timepoint, a voxel
  size from units (0.5 and 0.4 style attributes), an array with no group; stepped, reversed and integer
  selections; and each error above, including a plain tar, a gzip file that is no tar, a truncated archive, a
  Zarr v2 store, more than one timepoint and unread codecs, data types and chunk grids; and that open inflates
  the archive once for two arrays and decodes no chunk.

Only this one archive had its bytes read. The other 23 are taken to have the same layout from the record's
listing and their common origin; an archive that differs raises at open with what it holds.

`harness verify` of the crops reports only `crop.json has no licence`: the record block of the issue carries no
licence field, which is the record's to state, not the reader's.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
