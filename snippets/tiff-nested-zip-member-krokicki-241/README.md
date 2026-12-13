# tiff-nested-zip-member-krokicki-241

Reads one TIFF stack with `tifffile` when the TIFF is a member of a zip and that zip is itself a member of
another zip: a deposit whose one download is `Example_Data_.zip`, holding `Perinatal.zip` and `Adult .zip`, each
holding the z-stacks of one sample. One array is one TIFF: a raw channel, an instance-id label or a class-id
label.

- **URL.** Exactly one, the zip that holds the TIFF: `<outer zip url>::<inner zip member>`, the names as they
  are (spaces included), e.g. `https://zenodo.org/api/records/11521239/files/Example_Data_.zip/content::Example
  Data /Perinatal.zip`. No glob and no third `::`: the TIFF is named by `member`. That keeps the url one that
  `io.fetch` and `harness fetch` take, so a fetch job stages the inner zip and an offline job finds it. A url
  with a third `::` part fails at open and says how to write it.
- **`member`** (needed). The full name of the TIFF in the inner zip, e.g. `Perinatal/P3-DDX4.tif`.
- **Axes.** tifffile's `series[0].axes` mapped to `czyx`: `Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`, `X`; size-1
  axes other than y/x are dropped, the file's order is kept. A plain multi-page TIFF (tifffile `IYX`) and a
  tifffile "shaped" stack (`QYX`) are `zyx`, one page per z plane. Any other letter (`T`) fails at open and asks
  for `axes`.
- **dtype.** The file's, unchanged: uint16 intensities, **int32** instance ids and uint32 class ids in the
  example. Signed integer labels are returned as they are; the harness takes any integer label dtype.
  Deflate-compressed pages (and whatever else tifffile and imagecodecs decode) are decoded.
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` or ImageJ `unit` + `X/YResolution` + `spacing` when the file has
  them, else `None`: a plain TIFF's resolution tags describe print size (the example's say 1/1).
- **Access.** `file` whenever the inner zip was staged whole or the TIFF is a deflated member: every plane then
  costs no further network bytes. `plane` only when the inner zip is a stored member (read by range) and the TIFF
  a stored member of it: then the IFDs and the planes asked for are fetched.
- **`read`** decodes the pages the region touches, one at a time, and cuts the region from each; the last page
  decoded is kept, so the boxes of one plane cost one decode.

## How the bytes are reached

1. `io.open(url)`. A stored inner zip is read by range. A deflated one raises `NeedsFetch` and is staged whole
   with `io.fetch(url)`: the harness inflates it and checks its CRC, once per dataset cache (482 MB for the
   example's `Perinatal.zip`, 2.3 GB for `Adult .zip`).
2. The inner zip's directory is read with the stdlib `zipfile`, and the member's place from its local header.
3. A **stored** TIFF member is read at its offset.
4. A **deflated** TIFF member is read in place. A snippet writes nothing outside `io`'s staging, so the member is
   not extracted, and a 373 MB stack is not held in memory either. A deflate stream has no index, so the snippet
   keeps one in memory: while the stream is inflated forwards, a copy of the inflater's state (zlib's
   `decompressobj.copy()`, its 32 KiB window and its place in the stream) is kept every 2 MiB of inflated bytes
   (every 1/1024 of the member when it is longer than 2 GiB). A read starts from the kept state before the bytes
   it needs and inflates up to them, so a page costs its own bytes and at most one step before them. The first
   pass to reach the member's end compares its length and CRC with the zip's directory entry and raises on a
   difference.

`open_array` reads the zip's directory and the TIFF's IFDs. tifffile reads every IFD of a multi-page file to
know its series, and the IFDs of these files lie between the pages, so the open of a deflated member inflates
the member once (no pixel is decoded): about 3 s for a 1.0 GB stack, 0.3 s for a 6 MB label file. The kept states
of one open array take about 40 kB each (177 of them, 7 MB, for a 373 MB stack).

## Choosing params

No param needs `harness describe` or `harness list` (which prints only the url for a nested zip):

- `member`: smoke the binding without it. The error lists the inner zip's TIFF files with their sizes, then its
  other members:
  `params.member is not set in <url>; it is the full name of one TIFF in that zip, and its TIFF files are:
  'Perinatal/P3-APOCPrediction.tif' (5,836,215 B), 'Perinatal/P3-DDX4.tif' (372,989,354 B), ...; other members:
  'Perinatal/P3-Results.png', ...`. A name the zip does not hold, a folder, or a member that is not a TIFF gets
  the same list. (This costs the staging of the inner zip, which the binding needs anyway.)
- The inner zip in the url: one that the outer zip does not hold fails with the outer zip's members
  (`... has no member 'Example Data /Nope.zip'; it holds: 'Example Data /Adult .zip', ...`).
- `axes`: leave it out unless open fails asking for it, or the file's own axes are wrong (pages that are
  channels: `cyx`). One `czyx` letter per axis left after the size-1 axes are dropped; a wrong count fails at
  open with tifffile's axes and shape. Give the reason in the binding.
- Raw and label are separate arrays with the same url and different `member`s; the harness compares their
  shapes. The second array's `io.fetch` is a cache hit.

## Known limits

- One TIFF per array: no glob, no channel choice, no run of planes, no dtype conversion. Two channel files
  (`*-DDX4.tif`, `*-NR5A2.tif`) are two raws, not one `czyx` array.
- Only `series[0]`; other series and pyramid levels are ignored.
- A stack with one IFD for all its planes (ImageJ's way past 4 GiB) fails at open with its shape and page count:
  this snippet reads a page per plane.
- A deflated inner zip is staged whole however large, and each open of a deflated TIFF inflates it once to reach
  its IFDs. A page is decoded whole for any region of it.
- Zip members packed with a method other than stored or deflate (deflate64, zstd, ...) and encrypted members
  fail at open, naming the method.
- A TIFF that is directly a member of the url's zip (one level) is `tiff-zip-member-krokicki-17`'s. This snippet
  takes a plain zip url with `member` too, but reads a deflated member through the zip instead of having the
  harness extract it.
- `voxel_size_nm` units other than nm/µm/mm are treated as unknown.

## Example

`examples/zenodo-11521239-oocount-mouse-ovary-oocytes-3d.yaml`: both ovaries of the OoCount deposit, each with
its DDX4 stack as raw and its StarDist oocyte labels as the instance label. `Example Data /Perinatal.zip`
(482,175,209 B inflated) and `Example Data /Adult .zip` (2,315,794,940 B inflated) are deflated members of
`Example_Data_.zip`, each staged once; their TIFFs are deflated members of them, tifffile "shaped" stacks
(`{"shape": [278, 819, 819]}`, axes `QYX`) with no calibration. The folder in `Adult .zip` is `Adult /`, with the
space.

| member | member size | TIFF pages | array |
|---|---|---|---|
| `Perinatal/P3-DDX4.tif` (raw 0) | 372,989,354 B (264,408,354 packed) | uncompressed | `zyx [278, 819, 819]` uint16, 92..61267 |
| `Perinatal/P3-NR5A2.tif` | 372,989,354 B (206,611,891 packed) | uncompressed | `zyx [278, 819, 819]` uint16, 87..50023 |
| `Perinatal/P3-StardistOoCountLabels.tif` (label of raw 0) | 6,725,095 B | deflate | `zyx [278, 819, 819]` int32, ids 0..4591 (4,584 distinct), 13.0% nonzero |
| `Perinatal/P3-APOCPrediction.tif` | 5,836,215 B | deflate | `zyx [278, 819, 819]` uint32, values 0..2, 13.0% nonzero |
| `Adult /Adult-DDX4.tif` (raw 1) | 1,012,468,450 B | deflate | `zyx [302, 1921, 1921]` uint16, 0..39771 |
| `Adult /Adult-NR5A2.tif` | 1,289,346,946 B | deflate | `zyx [302, 1921, 1921]` uint16, 0..65535 |
| `Adult /Adult-StarDistOoCount_LABELS-Corr.tif` (label of raw 1) | 7,937,242 B | deflate | `zyx [302, 1921, 1921]` int32, ids 0..2129 (2,130 distinct), 0.71% nonzero |
| `Adult /Adult-StarDistOoCount_LABELS.tif` | 7,912,842 B | deflate | `zyx [302, 1921, 1921]` int32, ids 0..2065 (2,066 distinct), 0.71% nonzero |
| `Adult /Adult-APOCOoCount_Prediction-CORR.tif` | 7,907,802 B | deflate | `zyx [302, 1921, 1921]` uint32, values 0..4, 0.76% nonzero |
| `Adult /Adult-APOCOoCount_Prediction.tif` | 7,843,498 B | deflate | `zyx [302, 1921, 1921]` uint32, values 0..4, 0.71% nonzero |

Checked through this snippet, the harness's loader and `io`, on all ten members: the whole volume read through
the snippet, and 40 boxes of 256x256 on planes in random order, equal what `zipfile` + `tifffile` give for the
member's bytes. A random plane takes 11-23 ms (raw) and 6 ms (labels); the open of the adult's 1.0 GB stack
inflates it in about 3 s and leaves the process at 70 MB.

`harness smoke` passes with no warning, raw and label shapes `[278, 819, 819]` and `[302, 1921, 1921]`
(482,386,311 B fetched for `Perinatal.zip` and 2,316,416,986 B for `Adult .zip` the first time, 0 from the
cache). `harness crop --n 4` makes 4 crops with no rejection and `harness verify` finds their files sound (its
one complaint, `crop.json has no licence`, is the issue's record block, which has no licence key); the overlays
show the label outlines on the DDX4-stained oocytes in both ovaries. `harness describe --binding` reports both
labels as int32 with one 4-connected component for nearly every id (293 of 294 on plane 27 of the P3 label, 104
of 105 on plane 30 of the adult one), which is what instance ids look like.

The same urls with the other member names read the NR5A2 stacks, the uncorrected adult labels and the APOC class
maps; the binding's `reasons` say why they are left out.

Not from real data, on files written for the purpose and served by the harness's range server: stored and
deflated inner zips with stored and deflated TIFF members (all four combinations, `plane` access for stored in
stored); a plain zip url; ImageJ stacks with calibration and channels, an RGB page, a single page, `axes`; every
error named above; and the inflated-member file on random, all-zero and mixed data against the bytes themselves,
with a wrong CRC, a wrong length, a stream cut short and bytes that are no deflate stream.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
