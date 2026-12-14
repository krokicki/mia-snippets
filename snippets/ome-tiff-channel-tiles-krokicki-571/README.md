# ome-tiff-channel-tiles-krokicki-571

Reads **one page of a tiled TIFF** at a plain HTTP(S) URL **tile by tile**: `read` fetches, by range request,
only the encoded tiles (or strips) that overlap the requested y/x box and decodes those. It supersedes
`tiff-pyramid-tiles` and reads what that one reads, the same way (`level`, `index`, RGB pages as `cyx`). It
adds three things for a **multichannel OME-TIFF with one page per channel**:

- the page is chosen by the **channel's name** (`channel`), and an error lists the names;
- the array can be a **rectangle of the page** (`window`);
- a mask channel's value for **pixels nobody annotated** (`unannotated`) is never returned as a label.

## Why it exists

`tiff-pyramid-tiles` read the Expert masks of S-BIAD4192's `Figure4_5_Multichannel.ome.tif` (34816 x 34816,
21 channels) as whole pages, bound as binary masks. Those channels hold three values: **255** on the structure,
**0** on annotated background and **128** on every pixel that nobody annotated. Each class was annotated in
one rectangle only (2 to 17 % of the image, a different rectangle per class) and the rest of the page is 128.
A binary label is "not 0", so the unannotated 128 came out as foreground: masks that fill a whole crop, masks
that end on a straight line (the rectangle's edge), and four classes filled at once. The bytes were read
correctly; what they mean was not.

With this snippet such a class is bound as its rectangle: the EM channel and the mask channel with the same
`window`, the mask with `unannotated: 128`. Inside the rectangle the mask is 0 and 255 and nothing else.

## What it returns

A grey page (tifffile axes `YX`) is `yx`, an RGB page (`YXS`) is `cyx` with c the TIFF's sample axis. dtype is
the page's. `access` is `chunk`. Without `window` the array is the page; with it, the page's rows `y0..y1` and
columns `x0..x1`, and index 0 of the array is row `y0`, column `x0` of the page. `read(region)` equals
`tifffile`'s `page.asarray()[y0:y1, x0:x1]` indexed by the region. Nothing is resampled or normalised, and
the values are the file's (a mask stays 0 and 255).

`voxel_size_nm` is the OME-XML's `PhysicalSizeX/Y` (nm, µm or mm) when the page is found through the OME-XML
(`channel`, or a one-channel OME-TIFF with no param); with `level` it is `None`, as in `tiff-pyramid-tiles`:
a reduced page has another pixel size than the one the file states.

## Params, and how each is chosen

None needs `harness describe`: leave a param out or get it wrong and the error says what the file offers.

- **`channel`** (str): the channel's `Name` in the file's OME-XML. Bind a multichannel OME-TIFF with no
  `channel` and `harness smoke` fails with every channel's page and name:
  `... set params.channel to its name. By page: 0: '0 - EM (Supra55)'; 1: '1 - Glucagon Mask (Expert 1)'; ...`.
  The names say which channel is the image and which the masks. It needs an OME-TIFF of one image with
  `SizeZ` 1, `SizeT` 1 and one one-sample page per channel in order from page 0 (what tifffile writes for a
  `CYX` array); for any other file the error says why and `level` chooses the page.
- **`level`** (int, default 0): the 0-based page in file order, for files without such channels: the levels
  of a pyramidal whole-slide TIFF written one page per level. Not together with `channel`.
- **`unannotated`** (int): set it on a mask channel that marks unannotated pixels with a value of its own.
  Whether a mask does is the dataset's to say; where nothing says so, a mask that reads as one value over
  most of the image, with 0 and the foreground value only in a block, is the sign (`harness describe
  --binding` on the mask bound whole reports `fraction_nonzero` 1.0 on planes where the raw shows no such
  structure). With it, every `read` checks what it returns and raises if the value is among it.
- **`window`** (list `[y0, y1, x0, x1]`): bind the mask with `unannotated` and no `window`, and open raises
  with the rectangle to set:
  `... holds params.unannotated 128 outside rows 10240..14336, columns 28672..34816 ...: Set params.window to
  [10240, 14336, 28672, 34816] here and on the raw array this pairs with`.
  Give the raw array (the EM channel of the same file) the same window, without `unannotated`. A class
  annotated in its own rectangle is its own raw and label pair. A window outside the page raises with the
  page's shape.
- **`index`** (int): as in `tiff-pyramid-tiles`: the urls must stand for one file, and a glob that matches
  several needs the 0-based position of the one to read. One plain url per array is the safer binding.

## How the rectangle is found, and what guards it

Only when `unannotated` is given without `window`, open reads the mask page's smallest reduced copy (the
last SubIFD of the page, 272 x 272 for the file above: four tiles), takes the bounding rows and columns of
the pixels that are not `unannotated`, and then places each of the four edges on one line of the page itself
through the middle of the rectangle, four reduced pixels to either side of the edge (a reduced copy smears an
edge). That costs a few MiB, and it is the one case where open reads pixels; a binding with `window` set
reads none at open. If the bounding rectangle is the whole page, the array is the whole page. A page without
SubIFDs is not measured: open succeeds and the reads guard.

The rectangle is a bounding box, so it is right only where the annotated part is one rectangle. That is not
taken on trust: every `read` of an array with `unannotated` raises when the value is among the pixels it
returns, naming the rows and columns. A window that is too wide, or an annotated part that is not a
rectangle, costs the crops that touch the unannotated pixels (the harness reports each) and never yields a
label made of them. For the file above the five rectangles were also read whole at full resolution: each
holds 0 and 255 only, and the 300 pixels around each hold 128 only.

## Cost

`open_array` reads the 8-byte header and the IFD chain up to the chosen page, with that page's tile offset
and byte count tables, through `io`'s 1 MiB blocks. In a file written page after page the IFD of each page
follows its data, so page k costs about one block per page walked, once per file and job: the blocks are
cached and shared by the arrays of the same file (the example's smoke, which opens 24 arrays in five files
and reads one patch of each, fetched 70.5 MB). A 256 x 256 box
overlaps 1 to 4 tiles of 256 x 256. The file is re-opened for each `read`, from the block cache.

## Limits

- Interleaved samples only (`PlanarConfiguration` 1); `YX` and `YXS` pages only.
- `channel` needs the OME layout described above; levels stored in SubIFDs are not reachable as arrays
  (they are read only to find the annotated rectangle).
- One `unannotated` value and one rectangle per array. A mask annotated in several separate rectangles
  needs one array (and raw window) per rectangle, each found by hand; the read check still guards them.
- `unannotated` is compared with the page's own values; if the same value also means something inside the
  annotated part, this snippet cannot tell the two apart and the reads there raise.
- The server must answer range requests (`NeedsFetch` is not caught: a file staged whole is what this
  snippet is there to avoid).
- A step that makes requests is tried up to 6 times when the transport fails (timeout, dropped connection,
  5xx or 429, a proxy's 502), with pauses of 1 to 16 s (31 s in all: the 502s met in testing outlasted 7 s);
  any other error is raised at once.

## Tested on

`s-biad4192-prism-edx-pancreas-em` (BioImage Archive S-BIAD4192): five BigTIFF OME-TIFFs written by tifffile,
uncompressed 256 x 256 tiles, uint8, one page per channel (26, 26, 21, 11, 5 channels), each page with its
reduced copies in SubIFDs (5 in Figure 2, 7 in Figure 4_5). The example binds the EM channel of every file, the five GT masks of Figures 2 and 3 whole
(they are 0 and 255 over the whole image) and the five Expert 1 masks of Figure 4_5 each in its annotated
rectangle. Reads through the snippet were compared with `tifffile`'s `page.asarray()` on whole pages of
Figure 2 and on sub-regions (stepped, reversed, integer, empty and windowed selections).
