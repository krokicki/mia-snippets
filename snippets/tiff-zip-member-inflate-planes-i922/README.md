# tiff-zip-member-inflate-planes-i922

Reads a run of the pages of one multi-page grey TIFF that is a **Deflate member of a zip, without staging the
member**. It was written for a micro-CT volume kept as a 2.43 GB TIFF (1000 pages of 1000 x 1000 uint16, one LZW
strip each) deflated to 2.23 GB inside a 9.0 GB zip, on a host that sends about 18 MB a minute: `tiff-zip-member-i566`
fetches a deflated member whole, which for this one is about two hours. This reader inflates the member from the
zip in order and stops at the last page it is asked for, so the first 100 pages cost a tenth of the member.

For a member small enough to fetch, `tiff-zip-member-i566` (and `tiff-zip-member-class` for one class of a
class-id map) is the simpler reader, and the dataset cache keeps what it fetches; this one keeps nothing between
jobs.

- **URLs.** Exactly one file: `<zip url>::<member>`. A glob is accepted when it matches one file; more raise,
  and the error lists them. A stored member or a plain URL is read too, by range, through the same page reader.
- **Axes, dtype.** `zyx`: the pages `z_first..z_last` in file order, each page `yx`. The dtype is the file's
  (8-, 16-, 32-, 64-bit unsigned or signed integers, 32- and 64-bit floats, either byte order), or `uint8` with
  `class_id`. A run of one page still has its z axis.
- **Access.** `plane`. In the files this was written for a page is one strip, so any box costs its page.
- **Voxel size.** `None`. The example's pages carry an Avizo `BoundingBox` in their ImageDescription, six
  numbers without a unit; the file does not say what a voxel measures, so the snippet does not either.

## Params

- **`z_first`** (default 0), **`z_last`**: 0-based pages of the file, both included. Choose them from what a job
  can afford: reading page k costs the member up to page k, so the run should start at 0 unless the planes
  wanted lie elsewhere, and `z_last` bounds the cost of every job. Give a raw and its label the same two.
  **Set `z_last` for a large member.** Without it the page count is found by following every IFD to the last,
  which takes the whole file; that is done at open for a file of at most 256 MiB as stored and refused for a
  larger one. The refusal reads the first two IFDs and says about how many pages the file has (its size divided
  by the spacing of those two), and the size and dtype of a page: that is what `z_last` is chosen from. A
  `z_last` past the real last page is not noticed at open (nothing past the first IFD is read there); the read
  that reaches the end of the file raises, with the page count.
- **`class_id`**: for a semantic class-id map. The array is `uint8`, 1 where the file holds that value, so the
  file is bound once per class as a `binary` label. Which id is which class is not in the file: it comes from the
  record's classes (here the deposit's metadata: 0 rock grain, 1 brine, 2 hexadecane). A float file, or an id
  that its integer dtype cannot hold, raises at open.

Nothing here needs `harness describe`: the errors of `harness smoke` say what the file offers.

## How it reads

1. **The member.** `io.open(<member>)` raises `NeedsFetch` for a deflated member. The snippet then opens the zip
   itself (`io.open(<zip url>)`, range reads), reads the zip's directory and the member's local header, and
   inflates the member's Deflate stream with zlib. Only methods 8 (Deflate) and 0 (stored) are read; another
   method (Deflate64 is 9) raises, naming it.
2. **Cells and marks.** The inflated member is cut into cells of 4 MiB (larger for a member of more than
   4 GiB, so that there are about 1024 at most). When inflating first reaches a cell's start, a *mark* is kept: the
   offset of the next compressed byte and a copy of the inflater (`decompressobj.copy()`, its 32 KiB window and
   state, some tens of kB). A later read of bytes already passed inflates only the cells it touches, from their marks;
   the compressed bytes come from `io`'s block cache, not from the host. The last 64 MiB of inflated cells are
   kept, since libtiff writes a page's strip before the IFD that names it.
3. **Pages.** The TIFF header gives the first IFD; each IFD gives the next. The chain is followed only as far as
   the highest page a read asks for, and each IFD's offset is remembered, so every page is found once. Classic
   TIFF and BigTIFF are read. A page is parsed when it is read: strips (tiles are refused) of LZW, Deflate,
   PackBits or uncompressed data, Predictor 1 or 2, one sample per pixel, and it must have page 0's width, height
   and dtype. Only the strips that hold the rows asked for are decoded. The last 64 MiB of decoded strips are kept.
4. **Asking the host.** `io` sends a read longer than 8 MiB as up to 4 requests side by side, and this host is
   slow per connection. Before it walks to page k the snippet estimates where that page ends (from the spacing of
   the IFDs so far) and asks the zip for the compressed bytes up to there at once, 32 MiB at a time. A wrong
   estimate costs only the size of the following reads.

## Layouts that are refused

A deflated member has no index, so what a read costs is decided by where the file keeps its IFDs:

- **IFD beside each page** (libtiff and Avizo: strip, then IFD; tifffile: IFD, then strip). Page k costs the
  member up to page k. This is what the snippet is for.
- **All IFDs after the pixels**, or a first page that is most of the file: the first IFD lies far into the member.
  When reaching it would take more than 256 MiB of stored bytes, the open raises and says so: the layout forces
  the whole member.
- **First IFD at the start, the rest after the pixels** (ImageJ stacks): the open succeeds, and the step to a page
  whose IFD lies more than 256 MiB of stored bytes past the previous one raises with the same reason.
- **A header whose first-IFD offset is 0** (the dataset's `DRY_subvolume.tif`): raises at open; there is no chain
  to follow.

For all of these the reader that stages the member (`tiff-zip-member-i566`) is the one to bind, where the member
can be fetched at all.

## Tested

- **The example** (`drp-328-estaillades-hexadecane-brine-microct`): planes 0-99 of
  `0fw_subvolume_FILTERED.tif` (deflated member of 2,230,043,796 bytes) as raw, and the brine (1) and hexadecane
  (2) masks of `0fw_subvolume_SEGMENTED.tif` (33.5 MB) under the same `z_last`. Both files are written
  strip-then-IFD, a page every 2.43 MB of the raw and every 32 kB of the labels.
  - `harness smoke`: ok, all three arrays `zyx` `[100, 1000, 1000]`, 11,193,457 bytes fetched, 3.5 minutes, peak
    resident memory 105 MB. It warns that the labels are `uint8` where the record says `uint16`: the masks'
    dtype.
  - `harness crop --n 4`: 4 crops made, no errors, all on plane 97 (the sampler draws 4 on a plane),
    227,200,113 bytes fetched, a tenth of the raw member, in 22 minutes (the host sent 10-14 MB a minute on 4
    connections), peak resident memory 276 MB. `harness verify` passed every check of the PNGs and boxes; its one
    finding, `crop.json has no licence`, comes from the record excerpt the test was run with, which has no
    licence block. In the overlays the masks follow the dark pore space of the raw.
  - Against tifffile: the first pages of each member, inflated with plain zlib (no marks) and decoded by
    tifffile, equal planes 0-2 of the arrays; the masks of ids 1 and 2 equal `== id` of those planes (strided and
    reversed regions). The label planes hold the values 0, 1, 2.
- **Synthetic files** through a fake `io` and the harness's loader (not in the repository; CI admits only the
  snippet's directory): 334 files written strip-then-IFD and IFD-then-strip, classic and BigTIFF, both byte
  orders, uint8/uint16/int16/uint32/float32, LZW, Deflate, PackBits and uncompressed, Predictor 1 and 2, one and
  several strips a page, each as a deflated member, a stored member and a plain URL, with cells of 4 MiB and of
  3000 bytes; five kinds of file written by tifffile. Every file was first read back with tifffile, then random
  regions (int and slice indices, steps, negative steps, empty slices) were compared with the array, with and
  without `z_first`/`z_last` and `class_id`. With the kept cells cut to two, reads behind the furthest one
  resumed from their marks and matched. Also: what is read of the zip grows with the page asked for and not
  with the member; a `z_last` past the last page; a `z_first` past it; the refusal to count a large file, with
  its estimate; the three refused layouts above; a member that is not a TIFF; two urls.

## Known limits

- **Every job inflates again**, up to the highest page it reads. Marks live in memory and `io`'s block cache is
  the job's own; nothing is written to the dataset cache, since a snippet writes nothing outside `io`.
- **Pages before `z_first` are inflated** (not decoded) on the way: a run in the middle of a member costs
  everything before it.
- **The member's CRC-32 is not checked**: it covers the whole member, and the point is not to read it. A stream
  that ends early, a strip outside the file or one that decodes short raises.
- **Each array inflates on its own.** Two label arrays over one member (one per `class_id`) inflate it twice;
  the compressed bytes are fetched once, by `io`'s block cache.
- RGB and other multi-sample pages, tiles, JPEG and other compressions, 1- and 4-bit pages, Deflate64 members
  and encrypted members are refused, each with what the file has.
- Stored members and plain URLs were tested on synthetic files only. Following the chain there costs one 1 MiB
  block per IFD; for uncompressed pages evenly spaced in such a file `tiff-spaced-pages-zip-deflate64-krokicki-400`
  finds a page without the walk.
