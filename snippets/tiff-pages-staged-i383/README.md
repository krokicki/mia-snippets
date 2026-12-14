# tiff-pages-staged-i383

Reads one multi-page TIFF from a plain URL (or a zip member, `<zip url>::<member>`), **staged whole with
`io.fetch`** and read from the local copy with `tifffile`. Every page of the file is one z plane, in file
order, as stored. Exactly one URL per array, no glob, no params.

Why it exists: a plain multi-page TIFF has no table of its pages. Each IFD points at the next and they lie
between the pages' data, so a reader that opens the URL with `io.open` (every other TIFF snippet) has to walk
the chain by range requests before it knows the shape: one request for nearly every 1 MiB block of the file,
one after another. `Dataset1_overview - ORGANELLE CLASS LABELS.tif` of
`empiar-12885-aive-hela-fibsem-organelles` is 49 MB of 724 LZW pages on `ftp.ebi.ac.uk`, which drops a large
share of its requests; with `tiff-zip-member-4` and `tiff-zip-member-dtype-i351` every smoke ended in
`ProxyError: 502 Bad Gateway` or `RemoteProtocolError` before a shape was reported. Staged whole, the same
file is 6 requests of 8 MiB (each retried on its own by the harness), and the IFDs are walked on disk.

- **z is the page count.** The number of planes is the number of pages the file has, never what a description
  states. The EMPIAR labels were written by MIB: their ImageDescription is `BoundingBox ... |ImageJ=1.52p
  images=725 slices=725 unit=nm spacing=10.0 ...|MIB(...)`, and the file has 724 pages, as many as its raw.
  `tifffile`'s series is not used, so a file with a real ImageJ header that names more or fewer planes than
  it has pages is read by its pages too.
- **Axes.** `zyx` for pages of one sample per pixel; `zyxc` when a page has several (RGB). A file of one page
  is `yx` (`yxc`): no axis is added. There is no `axes` override.
- **dtype and values** as stored; nothing is converted.
- **What it refuses, at open, with what the file has in the message:**
  - pages that differ in shape or dtype (a pyramid, a thumbnail page): the message lists each shape with its
    page count and first page;
  - a file that says its pages are not all z planes: an ImageJ hyperstack with `channels` or `frames` above 1,
    an OME-TIFF with several images, time points or channels, an ImageJ stack kept behind one IFD (over 4 GB).
    `tiff-zip-member-4` reads those.
- **Reads.** Of a page stored in strips, only the strips that hold the rows a read asks for are decoded (with
  tifffile's own segment decoder: uncompressed, LZW, deflate, PackBits, predictors, either byte order);
  columns are cut after decoding. A tiled page, a page with separate sample planes and a JPEG page are decoded
  whole and then cut. Only the pages a read's `z` selects are touched.
- **Access** is always `file`: the whole file is in the dataset cache after `open_array`, and a later job that
  shares the cache opens it with no bytes fetched.
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` (with units), or a real ImageJ header's `unit` + `X/YResolution` +
  `spacing`. Otherwise `None`: the MIB labels are `None` (their description does not start with `ImageJ=`, and
  their X/YResolution tags, 11134183/2853866381 per inch, are not the 6.51 nm pixel).

## Params

None. There is nothing to choose: the file's pages are the planes. A binding that sets a param is refused by
the loader.

## When to bind it

A TIFF stack that (a) is small enough to stage whole (it is fetched whole whatever its size, against the job's
byte cap) and (b) costs a range reader many requests to open: many pages, compressed or otherwise not laid out
as one ImageJ block, on a host where requests fail. An uncompressed ImageJ stack (the raws and the Set4 mask of
this dataset) is opened by `tiff-zip-member-4` from its first IFD alone and should stay there: its pages are
then read by range, a few MiB per crop instead of the whole file.

## Known limits

- The whole file is fetched in `open_array`, before the shape is known: a 2 GB file costs 2 GB. `harness
  smoke` on a binding of three 35-49 MB files takes minutes on a slow host (see below).
- It cannot make a host reliable. `io.fetch` asks for the file in 8 MiB pieces, four at a time, and retries
  each piece three times; a piece that fails four times in a row fails the open. On `ftp.ebi.ac.uk` during
  the test, pieces came at about 45 kB/s per connection and many were cut mid-body.
- Pages are z planes or the file is refused: no channel, time, series or pyramid-level selection, no `axes`
  override, no `dtype` conversion.
- Every IFD is parsed at open and once more per plane read (local, about a second for 724 pages).
- A strip is the smallest unit decoded: a page saved as one strip is decoded whole.
- `voxel_size_nm` units other than nm/µm/mm are treated as unknown.

## Example

`examples/empiar-12885-aive-hela-fibsem-organelles.yaml`: EMPIAR-12885, four FIB-SEM overviews with labels,
all plain files under `https://ftp.ebi.ac.uk/empiar/world_availability/12885/data/`.

| array | file | snippet | stored | array |
|---|---|---|---|---|
| raw 0-2 | `Set{1,2,3}_-_AIVE_SOURCE_DATA/Dataset{1,2,3}_overview.tif` | `tiff-zip-member-4` | ImageJ stack, uint8, uncompressed, 1.5-2.0 GB | `zyx [724, 720, 2960]`, `[858, 806, 2930]`, `[618, 830, 2948]` uint8 |
| raw 3 | `Set4_-_AIVE_SOURCE_DATA/Dataset4_overview.tif` | `tiff-zip-member-4` | ImageJ stack, uint8, uncompressed | `zyx [311, 500, 500]` uint8 |
| label 0-2 | `Set{1,2,3}_-_AIVE_SOURCE_DATA/Dataset{1,2,3}_overview - ORGANELLE CLASS LABELS.tif` | this | MIB multi-page LZW, uint8, 724 / 858 / 618 pages, 49.3 / 47.9 / 35.7 MB | `zyx`, the shape of its raw, uint8 |
| label 3 | `Set4_-_AIVE_SOURCE_DATA/Dataset4_MitoClasss.tif` | `tiff-zip-member-4` | ImageJ stack, uint8, uncompressed, 77.8 MB | `zyx [311, 500, 500]` uint8 |

The raws and the Set4 mask stay with `tiff-zip-member-4`: uncompressed ImageJ stacks, opened from their first
IFD and read by range. (The 77.8 MB Set4 mask, fetched whole as an experiment, failed after 767 s with a piece
cut four times; by range it reads.)

`harness smoke` on this binding, from `ftp.ebi.ac.uk` through the job's proxy:

```
{"ok": true, "shapes": {"raw": [[724, 720, 2960], [858, 806, 2930], [618, 830, 2948], [311, 500, 500]],
 "labels": [[724, 720, 2960], [858, 806, 2930], [618, 830, 2948], [311, 500, 500]]},
 "warnings": [], "errors": [], "bytes_fetched": 142071463}
```

That was the second run. The first ended as the range readers did, `ProxyError: 502 Bad Gateway` after
46,763,688 bytes: five of the six pieces of the Set1 label had arrived and the sixth met a timeout and three
dropped requests in 21 seconds, all the retries a request has. The second run, in the same workspace, staged
the three labels in 19 minutes (36 requests, one cut body, recovered) and passed. So staging whole shortens the
time a file is exposed to the host's outages (about 5 minutes for 49 MB at four connections, against an estimated 17
minutes of one-by-one block requests) and a file that has arrived stays in the cache for the next run, but a
run can still fail on this host, and a rerun is then the remedy.

Checked on the staged Set1 label through this snippet: `zyx [724, 720, 2960]` uint8, `voxel_size_nm` None; each
page is 66 LZW strips of 11 rows; all 724 planes equal what `tifffile` decodes page by page, and so does a
strided, reversed sub-read of each run of 100 planes; the values are exactly 0-10, all eleven present, 64.4 % of
the voxels nonzero; one 256x256 patch reads in 5 ms; a second open with the file in the cache takes 1.4 s and
fetches 0 bytes. `harness crop --n 4` wrote four crops (10.3 MB more, the raw planes) with the organelle label,
and in the overlay the label outlines follow the membranes and organelle borders of the raw. `harness verify`
found the PNGs and checksums in order; its one error, `crop.json has no licence`, is the test record's (the
issue's Record block carries no licence).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
