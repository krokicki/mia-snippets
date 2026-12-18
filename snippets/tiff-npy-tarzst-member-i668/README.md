# tiff-npy-tarzst-member-i668

Reads TIFF slices and NumPy `.npy` masks that are members of a zstd-compressed tar archive (`.tar.zst`): one
member as a `yx` plane, or the members a glob matches as one `zyx` stack. Written for Zenodo record 19476729
(grapevine petiole micro-CT), whose every data file is such an archive and on whose zstd frames the earlier
`.tar.zst` readers fail.

- **URL.** Exactly one per array: the archive's plain URL. The members are named by a param, not by
  `<url>::<member>`, because `io` reads `::` as a zip member.
- **`member`** (needed): the full name of one file, or a glob over the full names (`fnmatch` syntax,
  case-sensitive, `*` also crosses `/`; a leading `./` of a name is dropped; `._<name>` files never match).
  - A full name, e.g. `nsd_images_annotations/images/20260212_151430_petiole33_00100.tiff`, is one file: the
    array is `yx`, and the walk of the archive stops at that file.
  - A glob, e.g. `petiole38/rec/*.tiff`, is a stack: the array is `zyx`, one file per plane, ordered by name
    with every run of digits compared as a number (`_2` before `_10`), whatever order the tar stores them in.
    Every file must have one shape and sample type. A glob is a stack even when it matches one file.
- **Choosing `member`: the listing.** Bind the archive's URL with no `member`. `open_array` then fails, and
  `harness smoke` shows its error, which says what the archive holds as far as it was walked: each folder with
  its number of files, their extensions and sizes; the files by name with their sizes (the first 100); and the
  text of the first `.md` or `.txt` member of at most 8 KiB (the first 1500 characters), which in an archive of
  annotations is where the class values are written. A name or glob that matches nothing fails with the same
  listing. Nothing else is needed to choose the params: the names say which mask belongs to which image, and
  the sizes which files are images.
- **`count`** (optional, with a glob): how many files the glob is to match. The walk stops at the `count`-th
  match in the archive's order; another number of matches raises. A tar stores files in the order they were
  added, not in the order of their names (the scan archives of record 19476729 begin with slice 155), so
  `count` is the full number of the files wanted, as the dataset's README or the listing states it. Without it
  the archive is decompressed to its end.
- **`limit_mib`** (optional): stops the walk once that many MiB of compressed bytes were decoded. It bounds a
  listing: the first files of a 16 GB archive are seen for `limit_mib: 64` and not for the job's byte cap. With
  a `member` that the walk has not reached by then, open fails with the listing so far.
- **Files.** A TIFF of one grey page (one sample per pixel; boolean, integer or float samples). Where its
  strips are uncompressed and lie one after the other, as tifffile writes them, a read takes the rows asked for
  out of the stream; a compressed, tiled or scattered page is decoded whole by tifffile, one file held at a
  time. An `.npy` file of format version 1.0 or 2.0 holding a 2D array (rows, columns) in C order, boolean,
  integer or float; object arrays are refused and nothing is unpickled. The array's dtype is the file's, in
  native byte order: a mask saved as floats is not turned into integers. Any other file raises with what it is.
- **Voxel size.** `voxel_size_nm` is `None`: an `.npy` states none, and the TIFFs this was written for carry
  resolution tags of 1/1 without a unit. The binding takes it from the record.
- **Pairing.** A label array pairs with the raw array the binding names; the snippet does not compare names.
  Two stacks pair plane by plane when their files carry the same names up to a suffix, since both are ordered
  by name; the binding's `reasons` say why they do.

## How the archive is read

A `.tar.zst` has no index, and a zstd frame can only be entered at its first byte: a member is reached by
decompressing everything before it. The compressed bytes come through `io.open`, 32 MiB at a time (four range
requests at once), are cached by `io` and count against the job's byte cap. The decompressed stream is never
held: it is produced a piece of about 16 MiB at a time, and the decoder's state is kept every 64 MiB of output
(8 MiB each, the frame's window), so a plane is read again by decoding at most the 64 MiB before it, not the
archive. The arrays of one job share one walk, which goes as far as the furthest member wanted; the first 8 KiB
of every file are kept as the walk passes, so opening an array reads headers and no pixels.

The harness environment has no streaming zstd decoder, only `imagecodecs.zstd_decode`, which decodes a complete
frame. The snippet therefore cuts the frame into pieces, each decoded as a frame of its own that first restores
what the earlier blocks left behind: the window (as raw blocks), the three repeat offsets (three one-sequence
blocks) and the Huffman table of the literals (a block holding only the literals section of the block that last
set it, with no sequences). The FSE tables of the sequences are not restored: a piece starts only at a block
that sets all three itself. After each piece three probe blocks read the repeat offsets back. This differs from
`mrc-objl-tarzst-member-krokicki-203` in one point, which is why that snippet fails on these archives: it
restored the Huffman table by decoding whole earlier blocks again, and their sequences, met out of place, can
ask for an offset of 0, which libzstd reports as corruption (annotations.tar.zst, compressed offset 454312747).
The frames of this deposit repeat entropy tables in about 60% of their blocks; the piece boundaries fall on
the other 40%.

## Tested on

`annotations.tar.zst` of Zenodo record 19476729 (806,408,331 bytes; md5 as Zenodo states it): the piecewise
decode is byte for byte the 1,376,440,320 bytes that `imagecodecs.zstd_decode` gives for the whole file, with
pieces of 128 blocks over the whole file and with a piece cut at every block that allows it over the first
300 MB. The example binding reads its 42 images and 42 masks. Of a scan archive (`petiole38_raw_rec.tar.zst`,
a frame without a content size, pax headers) only the first 16 MiB were read: enough to list its first member.

## Known limits

- **Large archives cost what lies before the member.** Reaching a file means fetching and decompressing the
  archive up to it, in every job (`io` caches the bytes within a job). A stack needs the archive up to its last
  file in archive order. The scans of record 19476729 are 5.4 to 51 GB compressed with the slices in no order
  of their names; the smallest (228 slices, about 4.4 GB of compressed bytes before the last slice) fits a
  5 GB byte cap once, the others do not. There is no start offset: nothing in a zstd frame says where a block
  begins, and a block cannot be decoded without the window and tables before it.
- **A frame that never sets all three FSE tables in one block** for 4096 blocks in a row is refused with an
  error that says so; a frame that needs a dictionary is refused. The frame's checksum is not verified
  (`io` checks the lengths of what it fetches; a damaged block fails to decode or to read back its offsets).
- **Memory.** One kept state per 64 MiB of output, 8 MiB each for a frame with an 8 MiB window: 170 MB for
  the 1.4 GB annotations archive, about 750 MB for a 6 GB walk.
- One member is one plane: multi-page TIFFs, colour TIFFs and `.npy` arrays of other than two dimensions are
  refused. HDF5 members (the raw projections of the scan archives) are not read.
- A label is not placed inside a taller stack: a mask of one slice pairs with a raw that is that one slice.
