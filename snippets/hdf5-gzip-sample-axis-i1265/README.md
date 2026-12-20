# hdf5-gzip-sample-axis-i1265

Reads **one sample** of an HDF5 dataset that stacks independent images along a **sample axis**, in an HDF5 file
that is **gzip-compressed as a whole** (`.h5.gz`) at a plain URL. Written for NuCorpus-15M (Zenodo 17394716,
18168877, 18168975): 20 parts, each a gzip stream of 6.1 to 8.2 GB around one HDF5 file of 9.7 GB whose only
dataset, `images`, is 775870 crops of single DAPI-stained nuclei, stored `[775870, 112, 112]` uint8.

| `NuCorpus-15M_part_18.h5.gz` | stored | one array of this snippet |
|---|---|---|
| `images` | uint8 `[775870, 112, 112]`, contiguous | `key: images, index: 4400` → `yx [112, 112]`, crop 4400 |

No reader of plain HDF5 opens such a URL (the bytes at the URL are gzip, not HDF5), and a gzip stream cannot be
read by range: it has no index and starts only at its first byte. So this snippet inflates the stream from its
start, through `io.open`'s range reads, **only as far as the sample asked for**, and h5py reads the inflated
file through a file object over it. Nothing is staged whole and nothing is written by the snippet.

**One sample per array.** The first stored dimension counts crops cut from many places of many tissue
sections. It is none of c, z, y, x, and an `Array` has no other letters, so the sample axis is chosen with
`index` and is not an axis of the array. A binding that wants several samples binds the file once per sample
(same url and `key`, another `index`); the harness draws crops across the entries, and a 112 × 112 array is
cropped whole, one crop per entry. The entries of one file share one stream, one index into it and one open
HDF5 file within a job.

## What a sample costs

A contiguous dataset is its samples one after another, so sample `i` of `images` ends at byte
`14592 + 12544 * i` of the inflated file (the dataset starts at byte 2048), and reading it costs the compressed
bytes **from the file's start up to there**, once in a job. Every sample before it is then read at no further
bytes, in any order. Measured on part 18:

| sample | ends within compressed byte | |
|---|---|---|
| 0 | 12,288 | the open and sample 0 are `io`'s first block, 1 MiB |
| 400 | 2,945,024 | |
| 2000 | 14,516,224 | |
| 4400 | 32,079,872 | about 7.3 kB of gzip a sample here (12,544 bytes inflated) |
| 775869 | 6,106,356,234 (the whole file) | more than a job's byte cap of 5 GB |

So a binding chooses its indexes by what it may spend: the first 4401 samples are the first 31 MiB, a tenth of
the part (77,587 samples) about 0.6 GB if the rest compresses as the start does (the whole part: 0.63 of its
inflated size), and what lies behind the first 5 GB of the 6.1 GB, roughly the last fifth of the samples, is
out of reach of a 5 GB cap. The snippet does not know which tissue section a sample is from; the file does not
say (it has no attribute and no other dataset).

The compressed bytes are asked of `io` in reads that follow one another and double from 1 MiB to 32 MiB (four
8 MiB range requests side by side), so a look at the file's start costs one block and a long pass few
requests; a read is up to 32 MiB ahead of the furthest byte needed. They are counted against the job's cap
like any range read, and a read that would pass it raises `BudgetExceeded` as it is.

How bytes behind the furthest one are reached again: the inflated bytes are cut into spans of 8 MiB, and at
each span's first byte the inflater's state is kept (zlib's `copy()`: its 32 kB window, and up to 64 kB of
compressed bytes it has not taken yet) with the offset of the compressed byte it stands at. A span met before
is inflated again from its state, from compressed bytes that `io` has cached; the last six spans used are held
in memory (48 MiB). A whole part would be 1,161 states, by that bound at most some 120 MB (not measured).
Inflating is not what takes the time: 717 MiB of a synthetic file of this kind inflated in 5.4 s.

## What it reads

- **The file.** One url: a gzip file (`1f 8b`), one member or several one after another (they are one stream),
  that inflates to an HDF5 file. The superblock is looked for at byte 0 and, behind a user block, at 512, 1024,
  2048, ... as HDF5 does, and its end-of-file address is the length h5py is given for the file (h5py asks for
  its file's end when it opens it, and a gzip stream's end is not known before all of it is inflated).
  Superblock versions 0 to 3. A url that is plain HDF5, not gzip, or a gzip stream of something else (a
  `.tar.gz`) is refused with its first bytes.
- **Any layout h5py reads.** The dataset is read by h5py, so a chunked or filtered dataset is read too; its
  samples then cost the stream up to the last of their chunks, wherever the file put them.
- **When.** `open_array` reads the superblock, the groups on the path and the dataset's header: `io`'s first
  block (1,048,576 bytes) for part 18, whichever index. No sample is read before `read`.
- **`read`** hands h5py the hyperslab of the region at the sample. Ints, slices, steps and backward slices are
  read as numpy would; an index outside the array raises `IndexError`, an axis the array does not have
  `KeyError`.
- **Shape and axes.** The dataset without its sample axis, in `czyx` order whatever order the file stores.
  Default storage order by rank: `nyx` (a `yx` image per sample, this dataset), `nzyx`, `nczyx`; `axes` names
  another.
- **dtype.** The stored type, in native byte order. Text, references and compounds are refused.
- **`access`.** `plane` for a contiguous dataset (a box costs the stream up to its last row, so the plane is
  the unit), `chunk` for a chunked one.
- **Voxel size.** From the first of: `element_size_um` on the dataset (µm), `resolution` on the dataset (nm),
  `element_size_um` on the file's root; one value per spatial dimension or one per stored dimension, in storage
  order. `None` when the file has none (NuCorpus-15M has no attribute at all, and its record no voxel size).
  That part is tested on synthetic files only.

## Params

Each is chosen from this snippet's own errors; no other tool is needed.

- `index`: the sample, from 0. Left out, or outside the dataset, the error states what the dataset holds and
  what a sample costs (this one cost 1 MiB):

  ```
  params.index is needed, the one sample this array is (got None); dataset 'images' is stored as [775870, 112,
  112] (axes 'nyx', uint8, contiguous): 775870 samples along stored dimension 0, each yx [112, 112]. index takes
  a whole number 0..775869; bind the file once per sample wanted. A sample costs the gzip stream from its start
  up to the sample: sample i ends at byte 14592 + 12544 * i of the inflated file, and the samples before it are
  then read at no further cost
  ```

- `key`: the dataset. Left out, the root's one member is read when it is a dataset of numbers and the root
  holds nothing else (`images` here). Where the root holds more, or the key names nothing, the error lists the
  members of the one group reached, the first 12 with what they are:

  ```
  params.key 'image': there is no member 'image'; the file's root holds 4 members (a dataset with its dtype,
  stored shape and layout): flat (int64 [10], contiguous), images (uint8 [30, 16, 24], contiguous), names
  (|S1 [2], contiguous), train (a group)
  ```

  A key that ends at a group lists that group. (This listing is from a synthetic file: part 18's root holds
  `images` and nothing else.)
- `axes`: only when the file stores another order than `nyx` / `nzyx` / `nczyx`: one letter per stored
  dimension, `n` for the sample axis and letters of `czyx` for the rest, e.g. `ncyx` for
  `[samples, channels, y, x]` or `yxn` for a sample axis stored last. The file does not say which dimension is
  which, so the choice comes from the record and the stored shape in the errors above; it needs a reason in
  the binding.

## Known limits

- One sample per array, and a cost that grows with the index (above). All 775870 crops of a part are as many
  binding entries, and the last of them cost more than a 5 GB job may fetch; nothing here makes a run of
  samples one array, and nothing makes a gzip stream start in its middle.
- The samples of a job share the stream only within one process: a new job inflates from the file's start
  again (from `io`'s cache where the job has one).
- One url per array. The 20 parts are 20 urls, each bound by its own entries; the record gives one direct url
  (part 18), and the others are files of the three Zenodo records.
- Describing a group's members for an error opens the first 12 of them, and in a gzip stream a member's header
  may lie behind another member's data: that error can cost the stream up to the last header it opens.
- A tar archive whose first member is the HDF5 file is, to HDF5, a file with a 512-byte user block, and is
  read as that file; any other archive is refused. Archives are another snippet's work.
- Which stored dimension is the sample axis is the binding's statement (the default is the first).
- zenodo.org answered slowly during these tests: the first 1 MiB took 47 s to 2 min 43 s, and all 31 MiB 3 to
  5 min. Why was not looked into; the requests are `io`'s.

## Example

`examples/zenodo-17394716-nucorpus-15m-dapi-nuclei.yaml`: samples 0, 400, ..., 4400 of `images` in part 18,
twelve raws, no labels. With `MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke`: ok, no errors, no warnings; twelve raws `[112, 112]`; 1,048,576 bytes fetched (the open and
  the patch of raw 0, sample 0) in 2 min 43 s.
- `harness crop --n 4 --seed 1`: 4 crops made of 4 asked (capacity 12), raws 5, 6, 1 and 8 (samples 2000, 2400,
  400, 3200), each the whole 112 × 112 image; 17 draws rejected for overlap (a second draw on a raw is the same
  whole image), none for content; 32,505,856 bytes in 3 min 10 s. The crops show what the record describes: one
  bright nucleus on a dark background, values 0 to 253–255 (min 0, median 13 to 41). `harness verify` found one
  fault per crop, `crop.json has no licence`: the record block of the issue, all this test had of the record,
  carries no `license`.
- Through the loader and `io`, all twelve arrays read whole, the last first (so that eleven come from behind
  the furthest byte inflated), and a backward stepped box of each: equal to a separate, plain `zlib` inflate of
  the same compressed bytes cut at `2048 + 12544 * i`. 32,505,856 bytes in all.
- On synthetic files over the harness's range server, through the loader (15 tests): every sample asked of a
  contiguous stack for ints, slices, steps, backward and empty slices; a 50 MB file of six spans read forwards,
  backwards and in between, fetching the stream up to the sample and nothing twice; several gzip members;
  chunked and gzip-filtered datasets, ranks 4 and 5, big-endian floats returned native, `axes` `ncyx`, `yxn`,
  `xny`; superblock versions 0, 2 and 3 and user blocks of 512 and 1024 bytes; the voxel size attributes; a
  server without ranges (the file is then staged whole by `io.fetch`); a byte cap that stays `BudgetExceeded`;
  a gzip stream cut short, corrupt, or shorter than its HDF5 file says; and every refusal above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
