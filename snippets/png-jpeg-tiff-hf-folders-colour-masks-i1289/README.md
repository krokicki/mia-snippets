# png-jpeg-tiff-hf-folders-colour-masks-i1289

Reads the grey micrographs of one folder of a **Hugging Face dataset repository**, or the masks of another, one
file per z plane (`zyx`). Written for a repository (EMSeek) whose folders no catalog snippet reads together:

- **files named `.png` that are something else.** A file is a PNG, a JPEG or a TIFF by its first bytes, never by
  its name, and is decoded as what it is (`imagecodecs` for PNG and JPEG, `tifffile` for TIFF);
- **grey pictures stored with colour samples** (a three-component JPEG, an RGB PNG or TIFF): where R, G and B
  are equal on every pixel the plane is that one value, so the array has no c axis and its grey mask pairs with
  it. A file whose samples differ is not mixed down: it raises;
- **masks whose colours or grey levels stand for classes**: with `ids` the array is an integer label, each pixel
  the id that the mapping gives its colour (`'0,0,255'`) or grey value (`85`);
- **a folder whose files have a few sizes**: `size` makes one array per size.

z has no spatial meaning: plane k is the k-th file in natural order, a picture of its own.

## The url is the repository's file list

```
https://huggingface.co/api/datasets/<owner>/<name>/revision/<revision>?expand%5B%5D=siblings
```

huggingface.co serves no directory index (`harness list <folder url>/` answers 404), so no glob url can name the
files of a folder. This document of the Hub's API names every file of the repository at the revision (`siblings`,
each with its path as `rfilename`) in one request. It is the array's one url, and `files` chooses from it. Each
chosen path is read from `<host>/datasets/<owner>/<name>/resolve/<revision>/<path>`, percent-encoded (`Au@C` is
`Au%40C`), a request of its own that the Hub redirects to its CDN (`us.aws.cdn.hf.co` for the example), which
the job must be allowed too. `?expand%5B%5D=siblings` limits the answer to the id and the file names; without
it the answer carries download counts, so its validators change from day to day (it is read all the same).

Plain file urls are taken instead of a file list (the record's sample urls): the planes are the urls in binding
order, and `files` is refused.

## Params and how each is chosen

No param needs `harness describe`'s format parsers: each raises with what the repository or its files hold.

- **`files`** (with a file list, required): a glob over the repository paths, as the repository writes them
  (`nanoparticles/Au@C/image/[0-9]*.png`; `fnmatch` syntax, case-sensitive, `*` also crosses `/`). The planes
  are the matches in **natural order**: folder by folder, digit runs as numbers, so `2.png` comes before
  `10.png`. A raw takes the glob of its image folder and its label that of the mask folder; where both folders
  name their files `<n>.png`, plane k of the two arrays is the same n. Left out, or matching nothing, it raises
  with the repository's folders and their file counts by extension. `[0-9]*.png` leaves out macOS sidecars
  (`._1.png`), which are no pictures and raise at open or at read, naming themselves.
- **`ids`** (makes the array a label): a mapping of the masks' values to label ids. A key is a grey value
  (`255`) or a colour `'R,G,B'` (`'0,0,255'`); a grey value also stands for the colour (v, v, v), so one mapping
  reads masks stored grey and masks stored as RGB. Several keys may share an id (every colour `1` for a binary
  label). 0 / black is background, id 0, unless the mapping names it; every other value or colour of a file
  must be named. **How to choose it:** bind the mask folder without `ids` once. A mask with colours then raises
  in smoke with the colours of its first file and their pixel counts, written as keys, and with the colours of
  up to 25 evenly spaced files of the array and the number of files each is in:
  `... it holds 3 colour(s), 0 (1043733 px), '0,0,255' (4698 px), '0,255,0' (145 px). ... Across 22 of the 107
  files of the array (every 5th in plane order; the others were not read), the values and colours and the number
  of files that hold each: 0 (in 22), '0,0,255' (in 22), '0,255,0' (in 22)`. A grey mask raises nothing without
  `ids`: it is read as its values (0 and 255 for a binary mask, which a binding may keep), and
  `harness describe --binding` counts them. A file with a value or colour the mapping does not name raises when
  its plane is read, with the same two lists, so nothing is read as background unseen. The label is `uint8`
  when every id is below 256, else `uint16`.
- **`size`**: `[height, width]`; the array holds the files of exactly that size, in natural order, each plane
  its file and nothing added: one array per size. Open then reads the header of every file the glob matches
  (each is fetched for it). Without `size` the array's shape is the first file's, open reads that one header,
  and a file of another size raises when its plane is read, naming both sizes. **How to choose it:** a size
  that no file has raises with the sizes that are there, their counts and a first file of each, so bind
  `size: [1, 1]` once: `Their sizes [height, width], with the number of files of each and a first file:
  [1024, 1024] 174 (e.g. .../label/1.png), [2048, 2048] 8 (e.g. .../label/120.png)`. A raw and its label take
  the same `size`.
- **`count`**: the number of planes the array must have, after `size` (smoke's `shapes` gives it, and so does
  the error of a wrong count), so a changed repository fails at open instead of shifting z.

## What is read, and how

- **At open:** the file list and the first file, for its header (PNG: IHDR; JPEG: the frame header, found by
  walking the segments; TIFF: its first page's tags); nothing is decoded. With `size`, every matched file is
  fetched for its header.
- **At read:** a plane fetches its file whole and decodes it whole (a PNG's rows are one deflate stream, a
  JPEG's one scan; the TIFFs here are small). The last plane decoded is kept, so the crops of one plane cost
  one decoding. **Access** `plane`.
- **Formats:** PNG of 8 bits a sample, grey or RGB, with alpha or without; JPEG of 8 bits with one or three
  components; single-page TIFF of 8 bits, grey (MINISBLACK) or RGB, samples interleaved or in separate planes.
  A file with alpha is read where alpha is 255 on every pixel and raises otherwise. Palette, 16-bit and 1/2/4-bit
  PNGs, CMYK JPEGs and multi-page or MINISWHITE TIFFs raise, saying what the file is.
- **Without `ids`** (`uint8`): the file's values; colour samples only where R = G = B on every pixel. A file
  whose samples differ raises with its colours (a file with more than 64 is called a colour picture or a lossy
  mask, and no further file is read for the error).
- **Voxel size** `None`: the files of a folder need not share one (the example's Pd@C TIFFs state ImageJ
  calibrations that differ from file to file, and some none), and PNG and JPEG densities are print sizes.

## Known limits

- **Planes pair by position.** A raw and its label are two arrays over two globs; plane k of each is the k-th
  file in natural order. `count` pins both lengths and the harness refuses a label whose shape differs from its
  raw's, but a mask folder that lacks one file and holds one stray file would shift its planes unseen. With
  `size`, raw and label each measure their own files: a pair whose image and mask differ in size would fall
  into different arrays (in the example all 182 pairs of the one folder bound by `size` were measured and
  agree).
- **A binding names the file list, not the files.** The raw cache holds the list; the files are fetched when
  their planes are read, so a job that may not reach the host reads only planes an earlier job with a writable
  cache has read. The list's validators cover the names, not the contents; `<revision>` may be a commit id.
- Every file is a request of its own (a HEAD and a GET, each redirected), and huggingface.co limits an address
  to about 3,000 resolve requests in 300 s. A crop reads a handful; `size` on a folder of thousands of files is
  thousands of requests at every open with an empty cache.
- A plane is checked when it is read: a file this snippet refuses in plane 150 is found when plane 150 is read
  (with `size`, headers are checked at open). The survey in a colour error reads at most 25 files, so a rare
  colour can be missing from it; it is still refused, with its file's colours, when its plane is read.
- Colour pictures are not read (no c axis), nor masks that were smoothed or stored lossy (many colours). The
  ids say which colour a pixel has, not what the colour means: that is the binding's claim.
- Dataset repositories only (`/api/datasets/`), public ones. Files of differing size are never padded: there
  is no canvas, only `size`.

## Example

`examples/hf-gary23ai-emseek-materials-em-segmentation.yaml`: EMSeek (`gary23ai/EMSeek`), every image/label
folder pair of the repository, 18 raws with 18 labels.

Checked on the real data:

- **The file list**: 42,840 paths, the record's count; every material folder holds as many numbered files in
  `image/` as in `label/`, plus two macOS sidecars (`FeCrAl/label/._2.png`, `Au@C/image/._1.png`) that
  `[0-9]*` leaves out.
- **Formats by first bytes** (62 nanoparticle files decoded): Au@C, Au@SiN and CdSe@C images are JPEGs of
  4096 x 4096 with three samples, equal on every pixel of all 14 decoded; Au@Ge and Pd@C images and masks are
  uncompressed single-page TIFFs of 2048 x 2048 (two of five Au@Ge masks decoded are RGB TIFFs with equal
  samples); Fe3O4 and Fe3O4@SiO2 are grey PNGs of 668 x 1002 (all 34 files). Every nanoparticle mask decoded
  (32) holds 0 and 255 only.
- **metal_alloy_defects/FeCrAl**: the headers of all 182 images and 182 masks: 174 pairs of 1024 x 1024 and 8
  of 2048 x 2048 (numbers 120 to 127), image and mask of every pair alike. 31 masks decoded: greys 0, 85, 170,
  255 (one without 85). Every bbox row read has class 0, so the tables do not say which grey is which class.
- **atomic_defects/WSe2**: all 107 masks decoded: 1024 x 1024 RGB PNGs of black, (0,0,255) in 107 files and
  (0,255,0) in 106, no other colour.
- **atom_columns**: every mask of the 8 folders decoded (13,356 files, all 256 x 256 RGB PNGs): black and one
  to three pure colours per folder, listed with their file counts in the binding's reasons.
- **Planes through the snippet against a second decoding** (`imagecodecs` and `tifffile.imread` on the files'
  bytes): Fe3O4 z 7, Au@C z 9 (JPEG), Au@Ge z 54 and Pd@C z 10 (TIFF), whole planes and boxes with a step;
  the Au@Ge mask z 54 (RGB TIFF) as values and with `ids`; FeCrAl by `size`, z 120 of the 1024 array and z 3
  of the 2048 array, image and mask with `ids`; WSe2 mask z 10 with `ids`. All equal. Plane k was `<k+1>.png`
  in each, i.e. natural order.
- **Pairs through the binding**: atom_columns SrTiO3 z 2000 and 4283, MoS2 z 500, DyScO3 z 0, Pt z 1234: the
  raw equals `image/<z+1>.png` and the label the non-black pixels of `label/<z+1>.png`; the raw's mean under
  the mask is above its mean beside it in each (bright columns), and below it in FeCrAl z 100 (dark defects),
  so image and mask of one number lie on one grid.
- `harness smoke`: ok, 18 raws and 18 labels, 170,057,101 bytes from an empty cache in under 3 minutes (the
  file list, 36 first files and FeCrAl's 364 files for `size`). `harness crop --n 4`: four crops with their
  labels; `harness verify` passes them except for `crop.json has no licence` (the issue's Record block carries
  none).
- **Refusals** on the real files: no `files`, a glob that matches nothing, a wrong `count`, the sidecar
  `._1.png`, a colour mask without `ids`, incomplete `ids` (colour and grey), a `size` no file has, a file of
  another size without `size`, malformed `ids`.

Exercised on synthetic files only (a file list with a path that needs percent-encoding): an RGB PNG with an
opaque alpha, an RGB TIFF and one with its samples in separate planes, a grey JPEG, and the refusals of a
16-bit PNG, a transparent PNG, a JPEG cut short and a colour picture.

What the binding claims beyond what the files state, and a person decides: that FeCrAl's greys 85, 170, 255 are
object.txt's classes 1, 2, 3; which of WSe2's two colours is the lattice and which the defects; and that the
colours of the atom-column masks, bound as one class, need not be kept apart.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
