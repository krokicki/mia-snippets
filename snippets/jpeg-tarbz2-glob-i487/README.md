# jpeg-tarbz2-glob-i487

Reads a set of JPEG files that are members of bzip2-compressed tar archives (`.tar.bz2`) and presents it as one
array: one member per z plane, in the order of the member names. It is what `tiff-tarbz2-glob-krokicki-22` is
for TIFF, for JPEG; the catalog's JPEG tar readers take a plain tar or a tar.gz only.

Where the chosen JPEGs differ in height and width, `shape` names the size whose members are the array: one array
per size, each of the files' own pixels. Nothing is padded, cropped or resampled.

## What it reads

- **URLs.** Each URL is the plain URL of one tar.bz2 archive, with no `::` (`io` and the harness read `::` as
  a zip member; `harness list` does not list a tar). Several URLs are several archives of one array.
- **Files.** Every chosen member must be a JPEG of 8 bits per sample with one component (grey) or three
  (colour), of the baseline, extended sequential or progressive process, Huffman or arithmetic coded: what
  libjpeg decodes. A member that is something else (not a JPEG, CMYK, 12 bit, lossless) raises at open, naming
  the member and what it is. macOS `._` files are never chosen.
- **Axes.** Colour JPEGs are `zcyx`, `c` being red, green, blue as libjpeg converts the file's YCbCr; grey JPEGs
  are `zyx`. `z` is there for one member too: it is a stack of independent images, not depth. dtype `uint8`.
- **Planes.** The members of one URL are ordered by their full name, runs of digits compared as numbers
  (`Acrobeles_2` before `Acrobeles_10`), ties by the name's text; the URLs are concatenated in binding order.
  Archive order is not used. With `shape`, the planes are the members of that size in the same order.
- **Values** are the decoder's (`imagecodecs.jpeg_decode`), unchanged. The image is not turned by an Exif
  orientation.
- **Access.** `plane`. **Voxel size:** `None`, always: a JPEG's density (JFIF, Exif) is a print resolution, not
  a pixel size, and the example's files state none (density units 0).

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them).

- **`members`** (optional): a glob over the tar member names (`fnmatch` syntax: `*`, `?`, `[...]`,
  case-sensitive; `*` also crosses `/`; a leading `./` of a name is dropped), applied to every URL. Default:
  every regular member whose name ends in `.jpg`, `.jpeg` or `.jpe` in any case. Bind without it, or with any
  glob: when nothing matches, the error lists the archive's regular members by folder (the count and the first
  six names of each), e.g. `its 288 regular members: 109 in 'dataset/Bacterivore/': 'dataset/Bacterivore/
  Acrobeles_1.jpg', ...; 46 in 'dataset/Fungivore/': ...`.
- **`shape`** (optional): `[height, width]` in pixels. The chosen JPEGs of exactly this size are the array;
  the others are left out of it. It is needed only where the chosen JPEGs differ in size. Bind without it: open
  then fails and lists each size with its number of members and one member's name, e.g. `the 288 chosen JPEGs
  do not have one size ... 261 of 1040x1392 colour (e.g. 'dataset/Bacterivore/Acrobeles_1.jpg'); 27 of
  1936x2584 colour (e.g. 'dataset/Bacterivore/Butlerius_1.jpg')`. Bind one array per size that is wanted, with
  the same URLs and `members`, and say in the binding how many members each holds and how many are in none. A
  shape that no member has fails with the same list. The harness draws an array in proportion to its crop
  positions, so a few large images take more crops than their number suggests.
- Grey and colour JPEGs of one size are not one stack: the error lists both kinds, and `members` chooses one.

## Reaching the members

A tar.bz2 has no index of members and no byte range of one, and a glob needs every name, so each URL is staged
whole with `io.fetch` (counted against the job's cap once, then in the dataset cache). bzip2 is a row of blocks
that inflate independently, about 900 kB of the tar each, starting at any bit. `open_array` finds the block
marks, inflates every block once in file order to list the tar, reads each regular member's JPEG header (its
start-of-frame segment: process, bits, height, width, components) while its block is at hand, and keeps each
block's place in the inflated tar. `read` then inflates only the blocks the member lies in (one or two for the
example's files), each as a one-block bzip2 stream whose CRC `bz2` checks, and decodes the JPEG. No pixel is
decoded at open.

A JPEG is one entropy-coded stream, so a member is decoded whole for any region of it. The member decoded last
is kept, so the three `c` planes of one image, and the crops of one plane, cost one decoding.

The arrays of one job that name the same URL (the sizes of one archive) share one index of it.

## Known limits

- Bytes: every archive is fetched whole, even for one member. The record's other archives are up to 1.0 GB.
- Time: open costs one inflation of each archive at every job, as nothing is written beside `io`'s staging:
  3.4 s for the example's 46 MB (0.6 s to find the block marks, the rest bzip2), so about 75 s for 1 GB. After
  it a 256x256 crop took 52 ms (1040x1392) or 76 ms (1936x2584), the decoding of its member.
- Memory: the last four inflated blocks, a record per regular member of the archive, one member's bytes and
  one decoded image.
- Refused at open, naming the member: a chosen member that is not a JPEG, has 4 components (CMYK), 12 bits per
  sample or the lossless process; a chosen name the tar holds twice. A member not chosen is not judged.
- A JPEG cut short is found at read, not at open: libjpeg fills the rows it lacks without an error, so `read`
  raises when the member has no end-of-image marker behind its start of frame.
- One array per size. There is no canvas: images of a size no array names are in no array.
- A block mark is 48 bits and can occur by chance inside a block's data (about once in 10^5 archives of
  100 MB); a block that does not inflate up to a mark is tried up to the next three, and its CRC decides.
- Only bzip2: a `.tar`, `.tar.gz`, `.tar.xz`, `.tar.zst` or zip is refused by its first bytes, the error saying
  what the file is. Sparse tar members and links are skipped.
- One open file handle per archive is held as long as the job's `io`.
- No label form: the snippet reads images. It paints nothing from a folder name, a CSV or an XML.
- Read on real data: baseline colour JPEGs in a single bzip2 stream (the example). Grey, progressive, extended
  sequential and arithmetic-coded JPEGs, restart markers, headers longer than 4 kB, archives of several bzip2
  streams, several URLs and the error paths were exercised on synthetic archives only.

## Example

`examples/zenodo-14991205-sinfnet-nematodes-protists.yaml`: Zenodo 14991205 (SinfNet), the record's sample
`Nematodes_Trophic_Body.tar.bz2` (45,880,878 bytes; 49,018,880 bytes of tar): 288 brightfield images of
nematode bodies as `dataset/<trophic class>/<Genus>_<n>.jpg` in the folders Bacterivore (109), Fungivore (46),
Herbivore (90), Omnivore (19) and Predator (24), and six directory entries.

Measured on the downloaded archive:

- **Images**: all 288 are baseline colour JPEGs (YCbCr, 4:2:0), JFIF with density units 0, no Exif, no restart
  markers, each ending with its end-of-image marker. 261 are 1040x1392 and 27 are 1936x2584. The 27 lie in all
  five folders (Bacterivore 16, Herbivore 6, Omnivore 3, Fungivore 1, Predator 1), and no part of a name tells
  them from the others.
- **Order**: the archive stores the folders and their files in no name order; the planes are sorted by name.

Bound as two raws with `members: "*.jpg"`: `shape: [1040, 1392]` (`zcyx` 261 x 3 x 1040 x 1392) and
`shape: [1936, 2584]` (27 x 3 x 1936 x 2584), `uint8`. Every member is in exactly one of them. No label is
bound: this archive's only annotation is the class folder of each image, not a mask. The record's polygon and
box labels are in `Nematodes.tar.bz2`, `Amoeba.tar.bz2` and `Cells.tar.bz2`, whose URLs the record does not
list; reading them needs another snippet.

Read through the snippet from `zenodo.org` with the harness's `io` and compared with a separate decoding of the
downloaded archive (`tarfile` in `r:bz2` mode, the planes ordered by a sort written apart from the snippet's):
all 261 and all 27 planes are equal, and so are 60 random 256x256 crops of each array and reads with steps,
negative steps, an integer x and empty ranges. Plane 0 of the first array is
`dataset/Bacterivore/Acrobeles_1.jpg` and its last `dataset/Predator/Trischistoma_1.jpg`; of the second,
`dataset/Bacterivore/Butlerius_1.jpg` and `dataset/Predator/Stenonchulus_1.jpg`. Both use the same decoder, so
the comparison checks which bytes are read and where they are put, not libjpeg.

`harness smoke` passes with the shapes [261, 3, 1040, 1392] and [27, 3, 1936, 2584], no warnings, 45,880,878
bytes fetched. `harness crop --n 8` made 8 of 8 crops, none rejected, four from each array. One of the eight
shows a nematode; the others show the slide's background, since a body covers a small part of its image.
`harness verify` reports one error for each of them, `crop.json has no licence`: the issue's record block has
no `license` key.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
