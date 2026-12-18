# hdf5-targz-member-i799

Reads one HDF5 dataset, named by its key, of an `.h5` file that is a member of a gzip-compressed tar archive
(`basil.tar.gz` holding `basil/basil_vol001.h5`, whose `volumes/image` is an EM volume and
`volumes/segmentation` its neuron ids), as `zyx` (`yx` for a dataset of two dimensions). Exactly one URL per
array: the archive's plain URL. The member is named by a param, not by `<url>::<member>`, because `io` reads `::`
as a zip member.

It is written for members too large to fetch or hold: the MICrONS ground-truth archives it was tested on are
0.9 and 3.4 GB, and one member of the first is 2.36 GB. Neither the archive nor the member is held in memory or
written anywhere by the snippet.

- **Reaching the bytes.** A gzip stream has no index and can be inflated only from its first byte, and HDF5 is
  read by offset: a dataset's header lies wherever its writer put it (in these files, behind the data of the
  dataset before it). The snippet inflates the stream with `zlib` from compressed bytes that come through
  `io.open` (range requests in `io`'s 1 MiB blocks, which `io` caches and counts against the job's cap), and it
  builds the missing index as it goes: the inflated bytes are cut into spans of 8 MiB, and at each span's first
  byte the inflater's state is kept (zlib's `copy()`: the 32 kB window and the bit position, about 40 kB) with the
  archive offset it stands at. h5py reads the member through a file object over that stream:
  - a byte behind the furthest one read costs no network: its span is inflated from the kept state, 8 MiB at
    most, and the six spans used last are held (48 MiB);
  - a byte ahead of it extends the index up to that byte and no further. The compressed bytes are asked for in
    reads that double from 1 MiB to 32 MiB while they follow one another, so a pass over the archive is several
    range requests side by side, and a read runs at most 32 MiB ahead of what was needed.

  So the first read of a dataset costs the archive up to it, once per job, and every later read of it or of
  anything before it is cheap. The arrays of one binding that name the same archive share the index, the walk of
  the tar and the open HDF5 file: the label does not inflate again what the raw has passed.
- **`member`** (optional): the member's full name in the tar (`./basil/basil_vol001.h5` and
  `basil/basil_vol001.h5` are one name), or an `fnmatch` pattern for it (`*_vol001.h5`; `*` crosses `/`): the
  first regular member in archive order that fits. Default: the first regular member whose name ends in `.h5`,
  `.hdf5` or `.hdf`. `._<name>` files (the AppleDouble records macOS `tar` adds beside a file) are passed over by
  the default and by a pattern, and read only by their exact name. How it is chosen: leave it out for an archive
  that holds one HDF5 file. For an archive that holds several, open it once with a name that is not there: an
  archive without a fitting member fails with `... set params.member to one of its N files: <name> (<bytes>),
  ...`, the names and sizes of what it holds (the first 60). That error costs the whole archive, since a tar is
  listed only by walking it. A member costs every compressed byte of the archive before it, so the first member
  is the cheapest.
- **`key`** (optional): the dataset's path in the file (`volumes/image`; a leading `/` is allowed). It may be
  left out only where the file has one dataset of numbers with two dimensions or more. How it is chosen: open
  once without it, or with a key that is not there. The error lists every dataset of the file with its dtype
  and shape (the first 60), e.g. for `basil/basil_vol001.h5`:
  `... has no dataset 'image'; set params.key to one of its 4 datasets: volumes/image (uint8, 72 x 2560 x 2560),
  volumes/mask (uint8, 72 x 2560 x 2560), volumes/segmentation (uint16, 72 x 2560 x 2560), volumes/synapse (uint8,
  72 x 2560 x 2560)`. The raw is the dataset of the image; a label is a dataset of integers of the raw's shape.
  The list costs the member up to its last dataset header. No other tool is needed to choose it.
- **`axes`** (optional): the dataset's axes in stored order, letters from `czyx`, one per dimension. Default:
  `zyx` for three dimensions and `yx` for two. A dataset of four dimensions needs it (`czyx` for a
  channel-first stack), and open says so with the dataset's shape; for three dimensions set it only on evidence
  that the order is not sections, rows, columns.
- **Datasets.** Any layout h5py reads: contiguous (these files), or chunked with HDF5's own filters (gzip,
  shuffle, lzf). The dtype is the file's, in native byte order; a dataset of booleans is `bool`. Strings,
  compounds, scalars and lists of one dimension (the `annotations/*_ids` of the pinky and minnie volumes) are
  listed with the rest and refused as arrays.
- **Voxel size.** The dataset's `resolution` attribute: nm per voxel, one number per dimension in stored order
  (`[40, 4, 4]` on the basil and pinky volumes, `[40, 8, 8]` on minnie: z, y, x). With a channel axis, one number
  per axis or one per spatial axis. `None` when the attribute is missing, of another length, or not positive
  numbers. The unit is these files' convention (and CREMI's): the attribute carries none.
- **Access.** `plane` for a contiguous dataset: its planes lie one after another, a box costs the inflated bytes
  from its first row to its last, and a whole plane is one run. `chunk` for a chunked dataset. `read` returns the
  region asked for: per plane, one h5py read of the box from the first row and column wanted to the last, cut to
  the rows and columns asked for (steps and negative steps included); the planes of one read are taken in rising
  order, so a z-range is one pass over the stream.
- **Several gzip members.** A gzip file that is several gzip streams one after another (`cat a.gz b.gz`,
  `pigz -i`) is read as their concatenation; padding behind the last one is ignored.
- **A server without Range.** Where `io.open` or a range read raises `NeedsFetch`, the archive is staged whole
  with `io.fetch` and inflated from the staged file.
- **The job's limits stay what they are.** h5py reports a failed read of its file object as an error of its own;
  the snippet raises the error the read itself raised instead, so a `BudgetExceeded` or `HostNotAllowed` met while
  h5py reads reaches the harness as that.
- **Closing.** The snippet closes its HDF5 files when the interpreter exits (`atexit`). A file that h5py reads
  through a Python file object and that is still open then is closed by the HDF5 library's own exit handler,
  after the interpreter is gone, and the process ends with a segmentation fault (exit 139) after its report was
  written; this was seen on the first smoke run and is why the hook is there.

## Known limits

- Bytes and time: a dataset costs the archive up to its last byte read, so a label that lies deep in a large
  member costs most of that member even for one patch. In `basil_vol001.h5` the image is the first 472 MB of
  the member and the segmentation lies between 944 MB and 1.89 GB of its 2.36 GB.
- The MICrONS volumes are not all one grid. `basil_vol011.h5` has `volumes/synapse` of 48 x 1024 x 1024 beside
  an image of 56 x 768 x 768, and `pinky_vol503.h5` a segmentation of 100 x 512 x 512 beside an image of
  132 x 1024 x 1024: the snippet reads each dataset as it is stored, the files state no offset between them, and
  the harness refuses a label that is not of its raw's shape. Such a pair is not bound.
- `io` keeps the compressed blocks it fetched in the job's staging directory, so a job needs disk for the part
  of the archive it read.
- The gzip CRC is checked only by a read that reaches the end of the stream. Bytes damaged in the middle of the
  archive inflate to wrong values, or fail as `not a gzip stream that can be inflated ...`.
- One state per 8 MiB is kept for as far as the stream was read: 5 MB per inflated GB (basil.tar.gz inflates to
  9.0 GB).
- Refused at open, with a message naming the cause: several urls, a url with `::`, a file that is not gzip (a
  plain `.tar`, an `.h5` at its own URL), a gzip that holds no tar, a member that is a
  link, a sparse file or a directory, a member h5py cannot open (the error shows its first bytes), a key that is
  a group or a dataset that is no array of numbers.
- A float dataset is returned as floats: the harness refuses it as a label. HDF5 links to other files
  (external links, virtual datasets) are not followed: the member is the only file there is.
- Reads are not thread-safe: one process reads an archive with one thread.

## Example

`examples/micronsgt-zenodo-5760218-em-neuron-segmentation.yaml`: the MICrONS ground-truth EM volumes for neuron
segmentation (Zenodo 5760218), three archives `basil.tar.gz`, `minnie.tar.gz` and `pinky.tar.gz`. The binding
reads the first member of `basil.tar.gz`, `basil/basil_vol001.h5`: `volumes/image` as the raw and
`volumes/segmentation` as instance ids, both `zyx` 72 x 2560 x 2560 (uint8 and uint16), 40 nm in z and 4 nm in y
and x, access `plane`.

What the archives hold, as read while the snippet was written (every dataset is contiguous and has a
`resolution` attribute):

| member | datasets under `volumes/` |
|---|---|
| `basil/basil_vol001.h5` (2,359,300,096 B) | image, mask, synapse uint8 and segmentation uint16, 72 x 2560 x 2560 |
| `basil/basil_vol003.h5` | the same four, 96 x 1024 x 1024 |
| `basil/basil_vol005.h5` | the same four, 67 x 1024 x 1024 |
| `basil/basil_vol011.h5` | image, mask, segmentation 56 x 768 x 768; synapse 48 x 1024 x 1024 |
| `basil/basil_vol002.h5` (3,768,324,096 B) | the same four, 115 x 2560 x 2560 |
| `basil/basil_vol008.h5` | the same four, 48 x 1024 x 1024 |
| `basil/basil_vol004.h5` | the same four, 105 x 1536 x 1536 |
| `basil/basil_vol006.h5` | the same four, 68 x 1024 x 1024 |
| `pinky/pinky_vol503.h5` (first member) | image, mask, mitochondria uint8 132 x 1024 x 1024; synapse uint16 132 x 1024 x 1024; segmentation uint16 100 x 512 x 512; `annotations/blood_vessel_ids`, `nucleus_ids`, `object_ids` (int64 lists) |
| `minnie/minnie_vol027.h5` (first member) | image, mask uint8 and segmentation uint16, 72 x 769 x 769, resolution 40, 8, 8; `annotations/object_ids` |

The members are listed in archive order; the other members of pinky and minnie were not read.

Tested while it was written:

- `harness smoke`: ok, 233,832,448 bytes in 40 s (the shapes above; a patch of plane 0 of both arrays). The
  image's first plane is in the archive's first blocks; the segmentation lies 944 MB into the member, behind the
  image and the mask, which is what the bytes are for.
- `harness crop --n 4`: 4 crops on plane 17 (two placed on an annotation, two as drawn), the same 233,832,448
  bytes in 43 s: the segmentation deflates to almost nothing, so its planes cost little once the image is passed.
  `harness verify` found nothing wrong with them but the licence the test's record file lacked. Both commands
  exit 0.
- By eye: plane 36 with the segmentation laid over it shows the ids filling the cells of the image, their edges
  on the membranes, and one id over the empty resin beside the tissue. The annotated part is a rectangle inside
  the plane (the mask); outside it the label is 0.

- Against a plain inflate: planes 0, 36 and 71 of the image and planes 3, 40 and 71 of the segmentation, read
  whole through the snippet in scattered order, and a 256 x 256 box on planes 10, 18 and 26 of the segmentation,
  equal voxel for voxel what Python's `gzip` and `tarfile` stream out of the same archive at the offsets HDF5
  gives for the two contiguous datasets (2048 and 943,722,496 in the member).
- What the label holds (plane 36): the segmentation has 120 ids between 1 and 163 on 59% of the pixels and 0
  elsewhere; `volumes/mask` is 0 or 1 and 1 on 64%, and no id lies where the mask is 0.
- On archives made for the purpose (contiguous, chunked with gzip and shuffle, big-endian, four dimensions with
  `axes`, two dimensions, booleans; two gzip members with padding; a cut archive; a plain tar; a gzip without a
  tar; a link member; a byte cap met inside an h5py read; a host without Range): every region read equals the
  numpy array it was written from, and every error names its cause or lists the choices.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
