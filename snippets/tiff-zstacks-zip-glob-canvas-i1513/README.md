# tiff-zstacks-zip-glob-canvas-i1513

Reads a set of **independent grey z stacks**, one multi-page TIFF per stack (pages = z), that are **members of a
zip** and differ in depth, height and width, as **one `zyx` array, without staging any member**. It is for a
deposit of zips that each hold `images/*.tif` and `masks/*.tif` under the same file names: one raw array and one
label array per zip is the whole binding, where a reader of one member per array needs an entry (and a measured
page count) per file and a reader that stages members fetches the whole deposit in every job.

**This snippet adds voxels the files do not hold.** An array has one shape, so the stacks follow each other along
z, each with its own planes, on a canvas as high and as wide as the largest of them: a stack's voxels unchanged at
the canvas origin, 0 beyond its height and width. See *What the layout means*.

- **URLs.** `<zip url>::<member or glob>` (`fnmatch` syntax, `*` crosses `/`), e.g.
  `...zip::human_neurons_dodt/images/*.tif`; several urls (several zips) follow each other in binding order. Of
  what a glob matches only the names ending `.tif` / `.tiff` are taken (the folders also hold `Thumbs.db`); a
  member named without a glob is taken as it is. A member named twice raises; a glob or a name that matches
  nothing raises with the zip's folders and how many `.tif` each holds. Plain urls are refused
  (`tiff-zstacks-canvas-glob-i918` reads those).
- **Order.** Within a url, by file name as text (`20250811_135745_10.tif` before `20250811_135745_3.tif`), the
  folder being looked at only after it; so two folders that hold the same names have the same order.
- **Axes.** `zyx`, always. **Dtype**: the stacks', or `params.dtype`. **Access**: `plane`.
- **Voxel size.** `None`. The stacks of a set are written by different tools, most without any calibration; the
  ImageJ ones of the example say `unit=um`, `spacing=1.0` with X/YResolution 1/1, which is what a writer puts
  there when it knows nothing. The snippet asserts none.

## Params

All optional; a single stack whose first page states its page count needs none.

- **`partner`**: the name of the sibling folder that holds a file of the same name for every stack. Member
  `<dir>/images/x.tif` pairs with `<dir>/<partner>/x.tif`. Give it to the raw (`partner: masks` on
  `<dir>/images/*.tif`) and to the label (`partner: images` on `<dir>/masks/*.tif`). Then
  - both arrays hold the same stacks in the same order: a stack without a partner raises (the error names them
    and lists the zip's folders), so neither array can hold a stack the other lacks;
  - the two files of a pair must have one page size, and one page count where both state one; a pair that does
    not raises at open;
  - a stack whose own first page states no page count takes its partner's.
- **`shapes: [[depth, height, width], ...]`**, one entry per stack in the array's order. Stack k is the z planes
  from `start = shapes[0][0] + ... + shapes[k-1][0]`, `shapes[k][0]` of them; its voxel (p, y, x) is array voxel
  (`start + p`, y, x); the array is (sum of the depths, largest height, largest width).
  - With `shapes` the open reads the zip's directory and the first member's head, **not the head of every
    member** (about 1 MiB each, see *What a job costs*). Each member is checked against its entry when it is
    first read: page size, the page count its description states, and its dtype.
  - It is needed only where neither a stack nor its partner states the page count. The open then raises with the
    list as far as the files give it, `null` for each unknown depth.
  - **To learn the list**, give one of another length (`shapes: []`): the open measures every member and raises
    `params.shapes has 0 entries and the urls stand for 40 stacks. The array has 40 stacks (...); by the first IFD
    of 40 members and of their partners they are [[64, 964, 1292], ...] ... Give this array, and the array of the
    same names that pairs with it, shapes: [[64, 964, 1292], ...]`.
  - A raw and its label take the same list.
- **`dtype`**: a numpy type name. The stacks of one array must have one dtype; where they do not (masks written
  as `uint32` and as `int32` in one folder) the open raises, listing which stack has which. `dtype` then names
  the type the array presents: every stack is cast to it, and a value it cannot hold (a negative id for
  `uint32`) raises at the read that meets it. Integers go to any integer type under that check; anything else
  only where numpy casts safely.

Nothing here needs `harness describe`: every choice is listed by an error of `harness smoke`.

## How it reads

1. **The zip.** `io.open(<zip url>)` gives the zip by range; its directory comes from its tail. A member is
   located by its local header. Stored members (method 0) are read by range, Deflate members (8) are inflated;
   another method or an encrypted member raises.
2. **The head of a member**: the TIFF header, the first IFD and that IFD's values (classic TIFF and BigTIFF,
   either byte order). It gives the page size, dtype and compression, and the first page's `ImageDescription`
   the page count: ImageJ's `images=N` (with `channels` and `frames` 1) or tifffile's `{"shape": [Z, Y, X]}`. A
   description that states channels, time points or another page size raises: the file is not a grey z stack. A
   first IFD that names no next one is a stack of one page. A file whose first IFD lies behind its first page
   (libtiff writes a page's strips, then its IFD) is inflated that far, one page; a first IFD more than 64 MiB
   of stored bytes into the member is refused with the reason.
3. **Measuring** (an open without `shapes`). The heads of all members are asked for at once with
   `io.read_many`, which fetches the 1 MiB blocks they lie in over the job's four connections; then, in a second
   batch, the bytes up to the first IFD of the members that keep it behind their first page.
4. **Inflating.** A deflated member has no index: byte n is reached by inflating everything before it. Each
   member is inflated in order, only as far as a read needs, in cells of 4 MiB. At each cell's start a mark is
   kept (the place in the zip and a copy of the inflater), so a later read of anything already passed inflates
   only its own cells, from `io`'s block cache and not from the host. The last 32 MiB of cells, the last 32 MiB
   of decoded strips and the state of the last 4 members read are kept; a member dropped from those is inflated
   again from its start when it is read again (no bytes fetched).
5. **Planes.**
   - *A run*: an uncompressed stack whose description states the count, whose first page's strips follow each
     other and whose next IFD lies behind the last plane (ImageJ and tifffile write uncompressed stacks so, with
     the IFDs of pages 1.. after the pixels). Plane k is read at the first strip offset + k planes, only the rows
     asked for, as ImageJ and tifffile read such a file; the trailing IFDs are never reached.
   - *The chain*: any other file. The IFD chain is followed only as far as the highest page a read asks for.
     Pages are strips (tiles are refused) of uncompressed, Deflate (8 and 32946), LZW or PackBits data,
     Predictor 1 or 2, one grey sample of 8-, 16-, 32- or 64-bit integers or 32- or 64-bit floats, and every
     page must have page 0's size and dtype. Only the strips that hold the rows asked for are decoded.
6. **The page count is checked against the real IFDs as far as reads go**: a chain that ends before the stack's
   depth raises with the real count at the read that reaches its end, and so does a page `depth - 1` that is
   followed by another IFD. For a run the description is the file's own statement and its end must lie inside
   the file.

## What the layout means

- **z is not depth across stacks.** Within a stack's planes, neighbours in z are neighbours in the sample; the
  last plane of one stack and the first of the next belong to different stacks. A reader of the array as a volume
  must cut it at the running sums of the depths. The harness draws a plane crop on one plane, which never mixes
  stacks; a crop with a size along z can.
- **The fill is not data.** The 0 beyond a stack's height and width is black the image does not hold. With stacks
  of one page size (each zip of the example) there is no fill at all; bind the stacks of each page size as their
  own array to keep it so.
- **Pairing is by construction, not by a check of the harness.** With `partner` on both arrays (or the same
  `shapes`), stack k of the raw and stack k of the label are the two files of one name, at the same planes, rows
  and columns. The harness itself compares only the two arrays' shapes.

## What a job costs

- **Open, measured** (no `shapes`): the zip's directory and about 1 MiB per member (the block its head lies in;
  2 for a libtiff-layout image whose first page crosses a block), for the array's members and its partners'. The
  paired array reads the same blocks, which the job already holds. For `human_neurons_dodt` (40 pairs, a zip of
  1,788,995,751 bytes): 94,496,935 bytes, 5% of the zip.
- **Open, pinned** (`shapes`): the directory and one block.
- **A read**: plane p of a deflated stack costs the member from its start up to that plane (half a member on
  average; an image member of the example is 26 to 46 MB as stored, a mask under 1 MB), once per job; planes before it are inflated on the way, not decoded.
  Reads of several planes of one stack share that. A stored member costs the blocks the rows lie in.
- Nothing is kept between jobs: marks live in memory and `io`'s block cache is the job's own.

## Known limits

- The stacking along z and the fill, above.
- A crop job that draws from most stacks of a large deposit still fetches about half of every stack it touches.
  The snippet reports `plane`, so the harness gathers crops on few planes; the number of stacks touched is what
  decides the cost.
- A page count that is wrong towards the end of a stack is noticed only by the read that reaches it; one taken
  from `shapes` for a member not yet read is not checked at open.
- With `dtype`, only the values a read returns are checked against the type.
- The member's CRC-32 is not checked: it covers the whole member, and the point is not to read it. A stream that
  ends early, a strip outside the file or one that decodes short raises.
- Each array inflates on its own; the compressed bytes are fetched once per job.
- Grey z stacks only: no channels, time points, colour, palette, tiles, JPEG, pyramid levels or OME multi-file
  sets; a file with an unknown description is taken as pages = z. Zip members only; Deflate64 and encrypted
  members are refused.
- A file that keeps all its IFDs after compressed pixels would cost the whole member to open and is refused when
  that is more than 64 MiB.

## Example

`examples/zenodo-20797635-label-free-neuron-somata-3d.yaml`: Zenodo 20797635, six zips
(`{human,mice,rat}_neurons_{dodt,oblique}.zip`, 1.0 to 1.9 GB, 8,981,968,963 bytes in all), each with 40
`images/*.tif` and 40 `masks/*.tif` of the same names, every member deflated. Three kinds of image file:

| files | writer and layout | page count from |
|---|---|---|
| human and rat Dodt (80), 24 of mice Dodt | strips then IFD per page, Deflate, 65 strips a page, no description | the partner mask |
| 16 of mice Dodt | tifffile, IFD then Deflate strips, `{"shape": [61, 964, 1292]}` | its own description |
| the three oblique zips (120) | uncompressed ImageJ stack written by tifffile, one run, IFDs of pages 1.. at the end | `images=N` |

The masks are tifffile files (Deflate, 19 or 20 strips a page, `{"shape": [Z, Y, X]}`), `uint32`, and `int32` for
20 of mice Dodt. The binding is one raw and one label per zip, 12 arrays: Dodt 40 x 64 x 964 x 1292 (mice: 20
stacks of 61 planes and 20 of 64), oblique 40 x 30 (rat: 40) x 960 x 1280. Every zip has one page size, so no
array holds fill. `partner` on all twelve, `shapes` pinned, `dtype: uint32` on the mice Dodt label.

## Tested

On the data (zenodo.org, about 0.5 MB/s in all over four connections):

- **Single pairs**, the four files the issue names (`human_neurons_dodt/.../2025-10-17_19-18-20.tif`,
  `mice_neurons_dodt/.../2024-01-31_10-39-52_dodt_2.tif`, `rat_neurons_oblique/.../20250811_135745_3.tif`,
  `mice_neurons_oblique/.../20260209_160932.tif`), image and mask each with `partner` only: opened at 2.6 to
  4.3 MB a pair; planes 0 to 2 of all eight arrays equal what tifffile decodes from the member's first 4 MiB
  inflated with plain zlib (no marks), also in a stepped, reversed region; reading on to the last plane of image
  and mask (64, 61, 40 and 30 planes, which walks every IFD and passes the count check at the chain's end) took
  47.3, 49.0, 37.2 and 27.9 MB a pair, the size of the members.
- **A whole zip measured**: `human_neurons_dodt`, 40 images and their 40 masks, none of the images stating a
  page count: 94,496,935 bytes (5% of the zip's 1,788,995,751) in 188 s. All six zips, 480 members:
  453,898,988 bytes (94.5, 94.1, 99.5, 51.4, 58.3 and 56.1 MB), 5% of the deposit; every pair has one page size
  and the page counts agree wherever both files state one. `shapes` in the example are those lists.
- **`harness smoke`** on the example binding (12 arrays, `shapes` pinned): ok, no warnings, raw and label shapes
  equal, `[2560, 964, 1292]`, `[2500, 964, 1292]`, `[2560, 964, 1292]`, `[1200, 960, 1280]`,
  `[1200, 960, 1280]`, `[1600, 960, 1280]`, 15,594,220 bytes fetched.
- **`open_array` without `shapes`** on the raw and the label of `human_neurons_dodt` (`partner` only): both
  `[2560, 964, 1292]`, `uint8` and `uint32`, from the heads of the 80 members; a plane of stack 17 then cost one
  more block. The mice Dodt label without `dtype` raises the list of its 20 `int32` and 20 `uint32` masks; the
  human Dodt raw without `partner` raises the list with 40 `null` depths and the zip's two folders.
- **`harness crop --n 4`** on the example binding: 4 crops made (three on plane 181 of the human Dodt array, one
  on plane 2074), no errors or warnings, 78,508,780 bytes fetched in 4 min 8 s, peak resident memory 219 MB.
  `harness verify` passed every check of the PNGs and boxes; its one finding, `crop.json has no licence`, comes
  from the record excerpt the test was run with, which has no licence block. In the overlay the mask outline
  follows the soma in the raw.

On synthetic zips over the harness's range server, through the loader (not in the repository; CI admits only the
snippet's directory): five stacks of five sizes in one folder (a libtiff-layout Deflate file without description,
a tifffile Deflate file with several strips a page, an uncompressed ImageJ run, an LZW file with Predictor 2, a
single page) with `uint32` and `int32` masks, as a deflated and as a stored zip: raw and label by `partner`,
compared with the canvas built from the source arrays on whole, single-plane, stepped, reversed and empty
regions; the same array from `shapes` alone; the errors for mixed dtypes, a `shapes` of another length (with the
measured list), a stack without a count (`null`), a missing partner folder, a glob and a name that match
nothing, a wrong entry at open and at read, a count above and below the real one, and a value `dtype` cannot
hold. On 6 MB incompressible members: the open costs the heads and not the zip, a plane costs the member up to
it, reads behind the front resume from marks, and more members than stay open are read in turn.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
