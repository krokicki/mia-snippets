# tiff-stack-tarbz2-member-i682

Reads one multi-page TIFF stack that is a member of a bzip2-compressed tar archive (`.tar.bz2`) as one array:
each page of the file is one z plane, in the file's page order. It is for a stack as ImageJ saves it, 30 grey
pages of one shape in one file, packed alone or with others into a tar.bz2.

`tiff-tarbz2-glob-krokicki-22`, the other tar.bz2 TIFF reader, stacks members of one page each and refuses a
member with several; the tar readers that take multi-page members inflate gzip only.

- **URL.** Exactly one: the archive's plain URL, with no `::` (`io` reads `::` as a zip member).
- **`member`** (optional): the member's full name in the tar (`tifs/synapses.tif`), or a glob that matches
  exactly one member (`fnmatch` syntax, case-sensitive; `*` also crosses `/`). A name that is a member is
  taken as that member even where its characters read as a glob. Default: the archive's only regular member
  named `.tif` or `.tiff`, macOS `._` files left out. **How to choose it:** bind without it. An archive with
  one TIFF needs none; with none or several the error lists every regular member with its size:

  `.../tifs.tar.bz2 has 5 members ending in .tif or .tiff, and this snippet reads one; set params.member to one
  member's name. The archive holds 5 regular members: 'tifs/membranes-neurites-glia.tif' (15734092 bytes),
  'tifs/mithocondria.tif' (15734091 bytes), 'tifs/noise.tif' (15734090 bytes), 'tifs/sections-180-220.tif'
  (7869613 bytes), 'tifs/synapses.tif' (15734091 bytes)`

- **`palette`** (optional): `index`, for a palette (indexed-colour) stack whose colour map is not a linear grey
  ramp: the stored indices are returned (the ids of an indexed mask), never the map's colours. Without it
  such a file raises, quoting the map's first entries, so the error says when it is needed. A palette stack
  whose map is a linear grey ramp is read as its indices either way, since they are its grey values.

## What is returned

- **Axes and shape.** `zyx`: z counts the pages in file order, y is the row and x the column as stored (the
  Orientation tag is not applied). A file of one page is `yx`.
- **Values** are the stored samples in the file's dtype, in native byte order (the example's files are
  big-endian). Nothing is scaled, inverted (a min-is-white page stays as stored) or renumbered.
- **Which files.** Every page must be a grey page (TIFF axes `YX`) of one shape, dtype and photometric
  interpretation; every directory is read at open, so a file that is not one stack raises there, listing the
  kinds of page with their page numbers. Refused at open, saying what the file states: an ImageJ hyperstack
  (`channels` or `frames` above 1, whose pages are not z planes only), an ImageJ description whose `images`
  is not the number of pages, pages with samples per pixel (RGB), an OME-TIFF (its OME-XML orders the planes,
  and this snippet does not read it), a member that is not a TIFF.
- **ImageJ stacks with one directory.** ImageJ writes a stack over 4 GB with a single directory and
  `images=N` in its description, the planes lying uncompressed behind each other. Such a file is read as its
  N planes from the first strip's offset, when they fit into the member; otherwise it raises.
- **Voxel size**, as the first page states it. With ImageJ metadata whose `unit` is a length (`nm`, `um`,
  `µm`, `micron`, `mm`, `cm` ...): y and x are the inverse of `YResolution`/`XResolution` in that unit, z is
  `spacing` in that unit, each only where the file has it. Without ImageJ metadata: y and x from the
  resolution tags when ResolutionUnit is centimetres. Pixels per inch are a print resolution and give none.
  `None` when the file states none: the example's label stacks say `unit=nm`, `spacing=50.0` and 0.25 pixels
  per nm, so `{z: 50, y: 4, x: 4}`; its raw stack has no unit and no resolution tags, so `None`.
- **Access** is `plane`: a page is one plane, and a region of it costs the bzip2 blocks its rows lie in.

## How the bytes are read

A tar.bz2 has no index of members and no byte range of one, so the archive is staged whole with `io.fetch`
(counted against the job's cap once, then in the dataset cache). bzip2 is a row of blocks that inflate
independently and start at any bit. `open_array` finds the block marks and inflates every block once in file
order, to list the tar and to read the member's TIFF directories, and keeps each block's place in the inflated
tar. No pixel data is decoded at open.

`read` then takes, plane by plane, the rows it is asked for. In an uncompressed page (the example) a row is a
byte range of the file, so only the bytes of those rows are read; in a compressed stripped page the strips
holding the rows are decoded and no others; a tiled page is decoded whole. Only the bzip2 blocks those bytes
lie in are inflated, each as a one-block stream whose CRC `bz2` checks; the last four are kept in memory.

## Known limits

- Bytes: the archive is fetched whole, even for one member of several (the example's largest is 6.6 MB).
- Time: open costs one inflation of the archive at every `open_array`, as nothing is written beside `io`'s
  staging: 0.6 s for the example's raw (6.6 MB, a tar of 7.9 MB), 0.9 s for `tifs.tar.bz2` (7.0 MB, 71 MB
  inflated). After it a 256x256 crop of the raw took 30 ms and the whole stack 0.4 s.
- Memory: the last four inflated blocks, the member's TIFF tags, and the rows of one plane. A block is
  900 kB of the tar at most before bzip2's run-length step, so a block of long runs (an empty label stack)
  inflates to more, up to about 46 MB.
- A block mark is 48 bits and can occur by chance inside a block's data; a block that does not inflate up to
  a mark is tried up to the next three, and its CRC decides.
- One member per array, one array per member: a channel axis, time points and series of files are not read.
- Only bzip2: a `.tar`, `.tar.gz` or `.tar.xz` is refused by its first bytes. Sparse tar members are skipped.
- One open file handle on the staged archive is held for the array's lifetime.

## Example

`examples/cardona-sstem-drosophila-vnc-trakem2.yaml`: a 30-section ssTEM stack of *Drosophila* larval ventral
nerve cord (Cardona et al., 4 x 4 x 50 nm) with four label stacks exported from TrakEM2, each stack the only
member of its own tar.bz2: ImageJ TIFFs of 30 pages, 512 x 512, big-endian, uncompressed, one strip per page.

| archive | array | dtype | values | voxel size stated |
|---|---|---|---|---|
| `sections-180-220.tif.tar.bz2` | raw | uint8 | 0..255 | none |
| `membranes-neurites-glia.tif.tar.bz2` | label | uint16 | 0..171, 170 ids | 4 x 4 x 50 nm |
| `synapses.tif.tar.bz2` | label | uint16 | 0..88, 85 ids | 4 x 4 x 50 nm |
| `mitochondria.tif.tar.bz2` | label | uint8 | 0..15, 15 ids | 4 x 4 x 50 nm |
| `noise.tif.tar.bz2` | label | uint16 | 0..4, 4 ids | 4 x 4 x 50 nm |

Each of the five arrays was compared with `tifffile.imread` of the member inflated by `bz2`: the whole stack,
every plane, 60 random 256x256 crops and a set of stepped, reversed and empty regions, all equal. The same
was done for the five members of `tifs.tar.bz2` through `member`. `harness smoke` fetched 6,982,276 bytes
(the five archives) in 5 s; `harness crop --n 4` wrote four crops whose overlays show the neurite outlines on
the membranes, the mitochondria on the dark organelles and the synapse elements at the clefts.

What the labels hold, for the binding's reviewer:

- `membranes-neurites-glia.tif`: id 168 is the membranes, one object: it covers 21.9 % of the voxels (17 to
  27 % of every plane, four times the next id) and lies on the dark lines of the raw (mean grey 85 under it,
  138 under the other ids). The other 169 ids are neurites and glia. 0 is 0.3 % of the voxels, and id 64 is
  not used. A crop of this label is therefore labelled nearly everywhere.
- `noise.tif` has labels in 4 of the 30 planes (0.1 % of the voxels); `synapses.tif` and `mitochondria.tif`
  in all 30 (4.0 % and 5.7 %).
- `tifs.tar.bz2` holds the same five stacks under `tifs/`. Its raw, membranes and noise stacks are equal to
  the standalone archives' voxel for voxel. `tifs/mithocondria.tif` (uint16, 13 ids) and `tifs/synapses.tif`
  (84 ids) are not: the standalone archives are the later exports, and the binding reads those.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
