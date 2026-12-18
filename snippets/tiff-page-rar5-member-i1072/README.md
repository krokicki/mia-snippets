# tiff-page-rar5-member-i1072

Reads **one page of a TIFF that is a member of a RAR 5 archive** as one image: a grey page as `yx`, an RGB(A)
page as `cyx` (its samples), as the one plane its samples are copies of, or as the samples a binding names. The
archive is read by range requests: the member is found from the archive's headers and only its own packed bytes
are taken, so one image of a multi-GB archive costs its member.

It exists for TIFFs whose pages are **different pictures of one field**, not the z planes of a volume: ImageJ
stacks that put registered modalities and their class maps one behind the other (issue #1072: per fibre bundle
an SEM image, its 5-level classification, the registered fluorescence image and its classification, four RGB
pages). Each page is then an array of its own, chosen with `page`; a single-page mask beside it is read by the
same snippet with no further param.

| | `tiff-stack-rar5-member-i707` | `tiff-rar5-glob-krokicki-133` | this snippet |
|---|---|---|---|
| RGB pages | refused | read, one page per member | read |
| a member of several pages | one grey volume, `zyx` | refused | one page is one array (`page`) |
| the archive | range requests, the member only | fetched whole | range requests, the member only |
| two arrays naming one member | each unpacks it | - | they share its unpacked bytes |

No dependency on the allowlist reads RAR and a snippet may not run `unrar`, so the snippet carries its own RAR 5
reader: that of `tiff-stack-rar5-member-i707`, unchanged.

## Params

- **`member`** (required): the member's full name as the archive has it. An exact name wins, whatever
  characters it has. Only a value that is no member's name and contains `*`, `?` or `[` is a glob (`fnmatch`,
  case-sensitive, `*` also crosses `/`), and exactly one member must match it. `urls` holds one url, the
  archive's plain url; `<url>::<member>` is refused, since the harness reads that form as a zip member.
  **How to choose it:** bind any name. When `member` is missing, matches nothing or matches several members,
  the error lists the archive's files folder by folder (up to 80 names a folder); copy a name from it.
- **`page`** (required for a file of more than one page): the 0-based index of the page the array holds.
  **How to choose it:** bind the member without it. The error states what the file offers:
  `it has 4 pages (0 to 3), each RGB uint8 of 1476 x 3180 (y x), an ImageJ stack (slices=4); ImageJ's names of
  them: 0 '1____z0.0.tif', 1 '4____z3.0.tif', ...`. A file says how many pages it has and what their layout is,
  not what they show: that comes from the record (its notes, the paper's figure). Where the record leaves it
  open, bind each page as a raw of its own and look at them with `harness describe --binding` (min, median and
  max per channel: a class map has a few values, an image many) or in a test crop. A file of one page needs no
  `page`.
- **`samples`** (optional, RGB(A) pages only):
  - left out: every sample is a c plane in file order (`cyx`, c = R, G, B and alpha where the page has it);
  - `grey`: the colour samples are identical copies, as of a grey image saved as RGB, and the array is that one
    plane (`yx`). Every read compares the samples of the pixels it takes and raises where they differ, with the
    count and the first differing pixel, so a colour page is never read as grey. Alpha is not compared;
  - distinct letters of `rgb` (`rgba` with alpha) in the order they become c, e.g. `rg` where blue is empty;
    one letter gives `yx`.

  **How to choose it:** `grey` where the record says the page is grey stored as RGB; a read that finds
  otherwise says so. For a colour page leave it out, or leave a sample out that holds nothing: `harness describe
  --binding` gives each channel's min and max on the middle plane. A value that does not fit (a letter the page
  has not, `samples` on a grey page) raises with the page's samples.

One page is one array. Each further image is a further entry of the binding's `raw`, and a mask a label with
`pairs_with`; the snippet compares nothing between arrays.

## What it reads

- **Files.** A TIFF of one or more pages, either byte order, classic or BigTIFF. The chosen page is grey (one
  sample a pixel, `MINISBLACK` or `MINISWHITE`, values as stored) or `RGB` with 3 or 4 interleaved samples, of
  whole bytes (8, 16, 32 bits, float included). Refused at open, with the page's layout: palette pages, samples
  in separate planes, other photometrics, a member that is not a TIFF.
- **Axes.** `yx`, or `cyx` with c the samples kept. No z: pages are not planes of a volume here (that is
  `tiff-stack-rar5-member-i707`).
- **Values** are the stored samples in the file's dtype, native byte order. Nothing is converted: an RGB class
  map stays three colour planes (this snippet does not turn colours into ids).
- **Pixel size.** `x` and `y` from `XResolution` / `YResolution` in the unit ImageJ's description states
  (`unit=nm`, µm, mm, ...), or in centimetres when `ResolutionUnit` is centimetre. Pixels per inch and files
  without a unit give `None`.
- **Where a page is.** When the first page states the number of pages (ImageJ's `images=`, the shape tifffile
  writes into its description) and is uncompressed, page k starts `k * height * width * samples * itemsize`
  bytes behind the first page's pixels and has the first page's layout. That is ImageJ's layout and what
  tifffile writes for the shape it describes; both put the other pages' tags behind all the pixels. A read
  takes the rows it is asked for from that place, so the first page of a 56 MB stack costs a quarter of it.
  Once a member has been unpacked to its end, the page's own tags are compared with the layout and place read,
  and a difference raises. Any other file (pages not stated, compressed pages, a stored member) is read from
  each page's own tags, the pages may differ in layout, and the error of a missing `page` lists each one; a
  compressed or tiled page is decoded whole by tifffile, once.
- **Access.** `file` for a compressed member: RAR data can only be unpacked from a member's first byte, so a
  region costs the member up to the last row asked for, bytes and time, and no more. What is unpacked is kept,
  and shared by the arrays of the job that name the member, so its second page continues where the first
  stopped. `plane` for a stored member's uncompressed page, whose rows are read in place by range. Open unpacks
  as far as the first page's tags; a compressed member whose first page does not state its pages is unpacked
  whole at open, to count them.

## The RAR 5 reader

As in `tiff-stack-rar5-member-i707`:

- **Container.** The signature, then headers with a CRC-32 each (checked): main, file, service, end. Where the
  main header's locator record names a quick-open record, the copies of the file headers it keeps are taken;
  otherwise the archive is walked header by header. No packed data is read to list an archive, and the list is
  made once per job and archive.
- **Compressed members** (methods 1 to 5, compression version 0, any dictionary size): Huffman-coded LZ77 with
  the four last distances, and the filters delta, x86 E8, x86 E8/E9 and ARM, decoded block by block and
  resumable.
- **CRC-32.** A member unpacked to its end is compared with the CRC-32 of its header and raises when it
  differs. A member read in part cannot be checked.
- **Memory.** Unpacked and packed bytes are kept for the members read last, 2 GiB over all arrays of the
  process; beyond that the member read longest ago is dropped and unpacked again if it is read again.
- **Refused**, with the reason, at open: a RAR 4 archive, one volume of several, encrypted headers; and for the
  chosen member: a solid archive, encryption, compression version 1 (RAR 7), an unknown unpacked size.

## Known limits

- Time: the unpacker is pure Python. A 56 MB stack of four RGB pages (5.7 MB packed) takes 4 to 5 s to its end.
- A member is held whole in memory once read to its end; a compressed or tiled page is decoded whole.
- A page read at the place its first page implies is compared with its own tags only when the member has been
  unpacked to its end; a read of an early page alone trusts the first page (ImageJ and tifffile write that
  layout).
- A file that tifffile wrote as several series: only the pages of the first one are counted when its
  description states a shape.
- An archive without a quick-open record costs a request per header to list (267 members: 19 MB counted by
  `io`, 13 s, once per job; later jobs read it from `io`'s cache).
- A host that does not serve ranges is not read (`io.open` raises).
- OME-XML and other calibration than the resolution tags are not read. Colours are not mapped to class ids.
- Stored members, counted pages, compressed (LZW) and tiled pages, RGBA, 16-bit and float samples, big-endian
  files and the refusals were tested on files written for the test (the TIFF reader behind a stand-in member),
  not met in real data.

## Example

`examples/recherche-data-gouv-rq2gei-gfrp-pp-multimodal.yaml`: multimodal microscopy of polished cross-sections
of glass-fibre/polypropylene composites (Recherche Data Gouv, doi 10.57745/RQ2GEI). One RAR 5 archive
(1,609,027,509 bytes, 267 members, not solid, every member packed with method 3, no quick-open record) behind a
Dataverse url that redirects to a presigned S3 url. Per fibre bundle (48 of them, three compaction ratios) it
holds a stack `*Bundles_Stack/CR*_L?M?.tif` and a folder of masks `*Binary_Masks*/CR*_L?M?/`.

What the files are (measured, all 48 bundles):

- **Stacks**: ImageJ 1.54f, big-endian, `images=4`, four uncompressed RGB uint8 pages of one strip each, 47.7 to
  56.3 MB; six shapes, from 1319 x 3359 to 1476 x 3180. Page 0 is the SEM image (R = G = B in every pixel of
  every bundle), page 1 its classification (6 colours), page 2 the registered fluorescence image (true colour,
  green dominant) and page 3 its classification, as the record's notes say; ImageJ's names of the pages
  (`1____z0.0.tif`, `4____z3.0.tif`, `6____z5.0.tif`, `2____z1.0.tif`) do not say it. Page 2's blue sample
  holds no picture: its mean is 0.4 to 1.2 of 255 in each bundle, against 18 to 114 for green and 3 to 72 for
  red, hence `samples: rg` in the binding.
- **Masks**: single-page grey uint8, values 0 and 255, on the grid of their bundle's stack in all 48 bundles:
  `SEM_Bundle_Mask.tif`, `SEM_GF_Mask.tif` (`SEM_GF_Green_Large.tif` in `CR0_L1M1`) and `FLM_Void_NoGF.tif`.

The binding names three bundles, one per compaction ratio, each as two raws (page 0 with `samples: grey`, page 2
with `samples: rg`) and three labels.

- **Every bundle** was read through the snippet: the four pages of the 48 stacks (page 0 as `grey`, page 2 and 1
  as `cyx`, page 3 with its samples reversed) and the 144 masks, whole, each member unpacked to the CRC-32 of
  its header, and compared with `tifffile.imread` of the unpacked member; a crop of page 2 read before the rest,
  strided, reversed and single-row regions were compared too. All equal; page 2 read as `grey` raises in all 48.
  276 MB fetched, 220 s, 2,076 MB kept at the end.
- A crop in the middle of page 2 unpacks 37.7 MB of a 56.3 MB member; page 0 alone a quarter of it.
- `harness smoke`: ok, 6 raws and 9 labels of equal shapes, 19 s, 21 MB fetched (19 MB of it the listing).
  `harness crop --n 4`: 4 crops, none rejected, 24 MB fetched, 19 s; in the overlays the glass-fibre mask
  outlines the bright fibre sections of the SEM image and the bundle mask ends at the bundle's edge.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
