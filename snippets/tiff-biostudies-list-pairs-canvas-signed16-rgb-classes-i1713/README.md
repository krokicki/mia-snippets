# tiff-biostudies-list-pairs-canvas-signed16-rgb-classes-i1713

Large single-page grey 16-bit TIFF montages and their RGB colour-coded mask TIFFs, as the rows of one
tab-separated BioStudies annotation list pair them, read as two `zyx` arrays: one pair per z plane.

Written for S-BIAD3875 (platinum replica EM of unroofed astrocyte membranes): 291 montages of 0.6-1.4 GB,
about 19-28.5k x 11-27.6k pixels, each with a mask of the same height and width, in 11 folders.

## Why the others did not read it

- The directory index of one folder (`E4-Viral-Rescue/kINPP5D/`) leaves out an image that the host serves and
  the deposit's lists name, so a reader that finds files by glob pairs 290 of 291 masks. This one takes the
  pairs from the list and never lists a folder.
- The images store two kinds of sample: 128 are plain little-endian TIFFs of signed 16-bit samples
  (SampleFormat 2, 7 rows a strip, the IFD at the end of the file), 163 are big-endian ImageJ TIFFs of unsigned
  samples with ImageJ's calibration of signed 16-bit values. Readers that take the first file's dtype refuse
  the other kind.
- The masks are RGB with five colours that mean classes, two of them grey (black and white).
- The files have six shapes, and an image is too large to fetch whole.

## What it reads

**url**: one, the list (`.../Files/file_list_seg_mask.tsv`): first line the column names, which must include
`Files` (the mask) and `source_image` (the image it belongs to); each further line one pair. A path is taken
below the submission's `Files/` folder when the list lies below one, else below the list's own folder, and is
percent-encoded. BioStudies keeps each list as `.json` too: give the `.tsv`.

**Planes**: the pairs that `rows` keeps and `drop` does not leave out, ordered by the image's path in code
point order (so `E4-Viral-Rescue/KdGFP/` lies before `E4-Viral-Rescue/kCALM/`; the list's own order is
another). Two arrays with the same `rows`, `drop` and `count` hold the same pairs in the same order, whichever
side they are. A file named by two chosen rows raises.

**Canvas**: every plane is `canvas` high and wide. A file lies unchanged from row 0, column 0 of its plane, and
the plane is 0 beyond it; an image and its mask therefore lie at the same place. Nothing is cropped or
resampled. A file larger than the canvas raises when it is read. When a mask plane is first read, its height
and width are checked against its image's header, and a mask on another grid raises.

**Images** (`array: images`): int16, `voxel_size_nm` as the first plane's file states it (pixels per centimetre
or inch, or per ImageJ `unit`). A file must be one page of uncompressed 16-bit grey samples whose rows lie in
the file one after another (one strip or consecutive strips), in either byte order:

- signed samples (SampleFormat 2) are returned as stored;
- unsigned samples in an ImageJ file whose description carries `cf=0`, `c0=-32768`, `c1=1` are returned with
  that calibration applied: value = stored - 32768. This is how ImageJ keeps a signed 16-bit image (162 of the
  163 such files here also say `PixelType = int16` in their Info). Every unsigned 16-bit number maps to one
  int16, so nothing clips or wraps; values are not widened to int32;
- any other file (unsigned without that calibration, compressed, tiled, several pages, colour) raises with what
  its header says.

A read takes the bytes from the first pixel asked for to the last, row after row, by range: about 10-14 MB for
256 rows here. An image is never fetched whole; a host that serves no ranges raises.

**Labels** (`array: labels`): uint8 class ids. A mask must be one page of 8-bit RGB (samples interleaved) in
strips, deflated or uncompressed, without a predictor. A pixel's id is the place of its exact colour in
`classes`. A read takes and inflates only the strips of the rows asked for (the masks here have one row a
strip; a file is 2-4 MB and the 1 MiB blocks a read meets are fetched). A pixel of a colour that `classes` does
not name raises, and the error counts every colour of that plane's mask. The masks state no pixel size, so the
labels' `voxel_size_nm` is None.

`access` is `chunk` on both arrays. `open_array` reads the list and the header of the first plane's file (and
on the labels its image's header, for the grid check); other headers are read with their planes.

## Params

- `array`: `images` or `labels`. Needed; without it the error names the two.
- `count`: the number of pairs the list gives after `rows` and `drop`. Needed; without it, or with another
  number, the error gives the number found and the folders of the rows with their row counts. It keeps a list
  that changes from shifting z unnoticed.
- `canvas`: `[height, width]`, the same on both arrays. Leave it out once: open then reads the header of every
  chosen file of the array's side and raises with the canvas that holds them and the shapes found, most
  frequent first. On the labels this costs the masks' first block each (about 290 MiB and 85 s for 290 masks here); on
  the images one or two blocks each (about 400 MiB and 150 s for 291), and the error also says which kinds of file the
  images are and which pixel sizes they state, naming the files of the rarer sizes. One pair alone is read at
  its own shape without a canvas.
- `classes` (labels only): the colours `[r, g, b]`, the k-th being id k. The first is id 0, which is also the
  fill beyond a file, so it should be the colour of "nothing here". Without it the error counts the colours of
  the first plane's mask, from which the colours are chosen; what each colour means is the deposit's to say,
  not the file's.
- `rows`, `drop`: fnmatch patterns over the `source_image` cells (case-sensitive, `*` also crosses `/`; a
  pattern without `*`, `?` or `[` is a whole cell), the same on both arrays. `rows` keeps only the pairs that
  match, `drop` leaves pairs out. A pattern that matches no row raises with the folders the list holds. Every
  error about one file says to drop its pair; `rows` binds a dropped pair as arrays of its own.

No param needs `harness describe`: each is chosen from the record's file list and from this snippet's own
errors.

## Limits

- An array has one pixel size, its first plane's. An image whose header states another (more than 0.1% off)
  raises when it is read, since the header of a plane is only read with the plane. The canvas error on the
  images finds such files ahead: drop them and bind them as arrays of their own.
- The harness draws crops anywhere on the canvas, so a crop may lie partly or wholly in the fill of a smaller
  file. On the canvas of the binding below a file fills 64% to 94% of its plane, and two smaller ones 48% and
  40%.
- Only the pixels that are read are checked against `classes`: a mask with a stray colour elsewhere opens and
  reads until a read meets it.
- BigTIFF images were not met; the header is read through tifffile, which reads them, but none was tested.
- The mask of a plane is not checked to be the annotation of its image beyond the list's word and the shared
  height and width.

## Tested on

`examples/s-biad3875-astrocyte-clathrin-replica-em.yaml`: all 291 pairs of `file_list_seg_mask.tsv` in two
pairs of arrays, 290 planes on a canvas of 28512 x 27648 at 1.186 nm and the one pair whose image states
0.8839 nm (`CEiNPP5D-10-24_gb14-B4_cell005`, found by the canvas error on the images) at its own
26752 x 26520.

- `harness smoke`: ok, no warnings, 14.6 MB.
- The mask of `E3vsE4/E3vsE4_K-D4/E4K-gb11_D6_cell031_inv.tif` (plane 104) read whole gives
  277,700,529 / 37,242,252 / 1,267,367 / 688,413 / 69,727 pixels for ids 0..4, the counts of the issue, and
  equals an independent decode of the file (tifffile, colours compared) pixel for pixel.
- Image boxes of 256 x 256 from plane 104, from `kINPP5D-10-25_gb13-E7_cell007_inv.tif` (plane 279, the file
  the folder's index leaves out), from a plain int16 file (plane 32) and from the 0.8839 nm pair equal the
  bytes of the same ranges fetched and decoded independently; the last rows and columns of each file are
  followed by 0. The calibrated ImageJ files and the plain int16 files then hold values of the same range
  (medians 8686, 13900 and 14222 in the three boxes).
- A 256 x 256 box of plane 104 chosen on a red region of the mask: the red ellipse lies on a domed clathrin
  lattice in the image, so image and mask are on one grid, unflipped.
- `harness crop --n 4`: 4 crops, 99 MB, no warnings; 13 draws rejected as unlabelled (id 0 only: white, or the
  fill). `harness verify` then finds one thing per crop, `crop.json has no licence`: the record block the
  snippet was written from carries no licence.
- Synthetic files of both kinds and masks, read through a stand-in `io`: every region form (indices, steps,
  negative steps, empty ranges, boxes across the edge of a file) equals numpy's indexing of the planes laid on
  the canvas, and each error above is raised.
