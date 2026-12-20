# nifti-channel-files-zip-glob-i1617

Reads 2D images that are stored the way nnU-Net keeps its inputs: **one single-plane NIfTI-1 file per channel**,
named `<case>_<cccc>.nii.gz` (or `.nii`), `cccc` being the channel's four digits. An RGB patch `FDS_000347` is
three files, `FDS_000347_0000.nii.gz` (red), `_0001` (green) and `_0002` (blue). The snippet presents the set as
one array: **one case per z plane, its channel files as the c axis**, `zcyx (cases, channels, ny, nx)`.

`nifti-volumes-z-run-zip-glob-i861` has no notion of a channel: it lays the same files end to end along z
(2100 planes for 700 RGB patches), which no label of 700 planes can pair with. The channel-file readers
(`png-channels`, `tiff-zip-channel-files-krokicki-104`, `tiff-timelapse-channel-files-i1280`) read PNG and TIFF.

- **URLs.** Each url is a file, a `<zip url>::<glob>` over a zip's members, or a `<dir url>/::<glob>` over an
  HTTP directory index (`fnmatch`; `*` also crosses `/`). `io.expand` resolves the globs. A glob that matches
  nothing raises with the zip's folders and how many files of each suffix they hold.
- **Names.** Every file the urls name must be `<case>_<cccc>.nii.gz` or `<case>_<cccc>.nii`, `cccc` exactly four
  digits. Any other name raises, listing the first of them: narrow the glob to the channel files. A file per
  case without a channel suffix (an nnU-Net label, `<case>.nii.gz`) is not this snippet's to read.
- **Cases.** A file's case is its url without `_<cccc>`, so files of one name in two folders are two cases. The
  cases come in the order of the bound urls that first name them, and within one url in the order of their
  **case file names `<case>.nii.gz`**, sorted as text. That is the name nnU-Net keeps a case's label under, so it
  is the order a glob over the label files gives (`nifti-volumes-z-run-zip-glob-i861` on `labelsTs/*.nii.gz`):
  plane i of such a label is case i here, as long as both globs match the same cases. The channel files' own
  names can sort otherwise: `s10_0000.nii.gz` comes before `s1_0000.nii.gz`, but `s1.nii.gz` before
  `s10.nii.gz`, and the label names decide. With zero-padded case numbers every one of these orders is the
  number order.
- **Channels.** c follows the channel suffixes found, in number order: with `_0000`, `_0001`, `_0002` c is 0, 1,
  2. Every case must have every channel. A case that lacks one raises at open, naming the cases and the channels
  with how many files each has; the glob can then choose the channels all cases have (`*_000[01].nii.gz`). The
  suffixes need not start at 0000 or be consecutive, so a glob can also bind a subset of the channels. What a
  channel shows (red, a stain) is not in the files: take it from the deposit's documents and say so in the
  binding. A file named twice raises. There is a c axis for one channel too, and a z axis for one case.
- **Files.** Single-file NIfTI-1 (`n+1`), either byte order, gzip or not (told by the content, not the name).
  A file is one plane: `dim` is 2D, or has 1 along z and every further dimension. A file with more planes
  raises: this snippet does not read a volume per channel file. Datatypes: (u)int8/16/32/64, float32/64. RGB,
  complex and NIfTI-2 files raise. The 348-byte header is parsed here (no nibabel).
- **Shape and dtype.** The first file gives `ny`, `nx` (`dim[2]`, `dim[1]`: NIfTI stores x fastest, so the plane
  is a C-order (y, x) block, returned as stored with no reorientation by the qform or sform) and the dtype. Every
  other file is checked against it when a read reaches it; one with another shape or dtype raises, naming both
  files. The dtype is the stored one (uint32 stays uint32 even when every value fits 8 bits, which the snippet
  cannot know without reading every file). A header with a `scl_slope` other than 0 or 1 is applied, with
  `scl_inter`, and gives float32 (float64 for 32-bit and wider stored types).
- **Voxel size.** `None` unless `voxel_size_from_header` is set. A NIfTI header always has a spacing, and a file
  written from a 2D image for nnU-Net has the writer's default (1.0 with the unit mm in the example's files), which is
  not the pixel size. With the param, y and x get `pixdim[2]` and `pixdim[1]` in the header's unit; z never has a
  size, because z counts cases.
- **Access.** `plane`. A gzip stream cannot be read in part and a file is one plane, so a read stages the whole
  file of each (case, channel) it asks for with `io.fetch` (a zip member is one request of the member's bytes,
  stored or deflated) and decodes it; the last planes decoded are kept (64 MiB). A region with `c` as an index
  costs one file, a whole plane as many files as there are channels. `open_array` reads the listings and stages
  the first file for its header; that file's pixels are not decoded until a read asks for them.
- **Transit failures.** A listing, or one file's staging and read, that fails in transit (a dropped connection,
  a timeout, a 5xx, 429 or 408 answer) is tried again after 2, 4, 8, 16, 32, 64 and 64 s, on top of `io`'s own
  tries of each request; what still fails names the url. Zenodo answered many requests with 502 and 504 when the
  example's record was written.

## Choosing params

- `voxel_size_from_header` (default false): set it to true only where the record or the deposit's documents say
  the NIfTI headers carry the real pixel size (images converted from a volume or from a calibrated slide). Leave
  it out for 2D images converted for nnU-Net, whose spacing is a default. Nothing has to be read from the files
  to choose it; if it is set on headers with no unit of length or no positive spacing, the error says what the
  header holds.

No other params: the files, and with them the channels, are chosen by the glob in the url.

## Known limits

- One plane per file. A case that is a volume (3D nnU-Net data) raises; such sets also tend to differ in shape
  from case to case, which one array cannot hold.
- One shape and dtype per array, checked file by file at read, not at open (only the first file's header is read
  at open). Cases of several sizes are bound as one array per size, each with its own glob or urls.
- Which label plane belongs to which case rests on names: the cases here and the label files of another reader
  must be the same set. The snippet cannot see the label's urls, so a raw glob and a label glob that match
  different cases give arrays of equal or unequal length that it does not compare. The example's binding states
  that the 700 names are equal.
- z is a stack of independent images in name order, not depth, and c is the files' channel suffix, not a colour
  the file declares.
- The pixels are returned in stored order; the header's orientation (qform, sform) is ignored. A label read by
  `nifti-volumes-z-run-zip-glob-i861` is in the same stored order.
- Each file is staged whole and one request: reading every plane of a set costs one request per channel file
  (2100 for the example), which a rate-limited host serves slowly.
- A huge single plane (a whole slide as one NIfTI) is decoded whole and may not fit the job's memory.
- Deflated zip members, plain `.nii`, big-endian files, 2D `dim`, `scl_slope`, HTTP directory globs, several
  urls and `voxel_size_from_header` were exercised on synthetic data only; the example is little-endian uint32
  `.nii.gz` members stored in a zip.

## Example

`examples/zenodo-7802211-liver-lipid-droplets-he.yaml`: Zenodo 7802211, `Corrected_Subset_B.zip` (68.4 MB), 700
H&E patches of 256x256 from liver whole-slide images. `imagesTs_subsetC_B/` holds 2100 members
`FDS_<6 digits>_<cccc>.nii.gz`, each `dim [256, 256, 1]` uint32 gzip, stored (not deflated) in the zip; the
deposit's README names `0000`, `0001`, `0002` as red, green and blue. The raw is `zcyx (700, 3, 256, 256)`
uint32, no voxel size. The label is `labelsTs_subsetC_B/*.nii.gz` through `nifti-volumes-z-run-zip-glob-i861`,
`zyx (700, 256, 256)`, values 0 and 1.

What was checked on the real files:

- The zip's listing: 700 cases, each with exactly the channels 0000, 0001 and 0002, and the 700 case names equal
  the 700 label names `FDS_000000` to `FDS_000699`.
- Every plane: the zip was downloaded and each of the 2100 channel files and 700 label files decoded separately
  (`zipfile`, `gzip`, `numpy`). All 700 x 3 planes read through the snippet equal their files, and plane k of the
  label read through i861 is the label file of case k. All 2100 headers are identical. The largest value in any
  channel file is 255 (the files hold 8-bit values as uint32); the channel means are 217.5, 191.9, 216.8, green
  lowest as H&E has it, and an RGB composite of c 0, 1, 2 shows pink and purple tissue with the label on the
  white droplets. 463 of the 700 label planes have no labelled pixel.
- `harness smoke`: ok, raw `[700, 3, 256, 256]`, label `[700, 256, 256]`, 1.3 MB fetched, one warning (the
  record has no dtype for the label). `harness crop --n 4` from zenodo.org made 4 of 4 crops (1.5 MB fetched; 10
  draws rejected as unlabelled, 6 as overlapping), and the preview's label outlines lie on the droplets.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
