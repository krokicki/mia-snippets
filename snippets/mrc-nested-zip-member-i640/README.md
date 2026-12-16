# mrc-nested-zip-member-i640

Reads one MRC volume when the MRC is a member of a zip and that zip is itself a member of another zip: a deposit
whose one download is `testing dataset and pretrained models.zip`, holding `Demo_Data_for_VSI_SR.zip` and
`Demo_Data_for_3D_IsoRecon.zip` (stored), each holding the volumes of some cells (deflated). One array is one MRC
file. The header is parsed by the snippet (`struct`), the zips and deflate streams with the standard library.

- **URL.** Exactly one, the zip that holds the MRC: `<outer zip url>::<inner zip member>`, the names as they are,
  e.g. `https://zenodo.org/api/records/14322457/files/testing%20dataset%20and%20pretrained%20models.zip/content::Demo_Data_for_VSI_SR.zip`.
  No glob and no third `::`: the MRC is named by `member`. That keeps the url one that `io.fetch` and
  `harness fetch` take, so a fetch job stages the inner zip and an offline job reads it from the cache. A url with
  a third `::` part fails at open and says how to write it.
- **`member`** (needed). The full name of the MRC in the inner zip.
- **Axes and shape.** `zyx`, `(nz, ny, nx)`, x fastest (mapc/mapr/maps 1 2 3, or 0 0 0 for unset); or `czyx`,
  `(phases, nz / phases, ny, nx)`, for the raw data of structured illumination (below).
- **dtype.** The file's: mode 0 int8 (uint8 in a file with IMOD's stamp, its signed-bytes flag undone), 1 int16,
  2 float32, 6 uint16, 12 float16, in native byte order. No conversion: a float volume stays float, so it is a raw
  and not a label.
- **Access.** `chunk` when the inner zip is read by range and the MRC is a stored member of it: a read then
  fetches its rows. `file` otherwise (a deflated MRC, or an inner zip the cache holds whole).
- **`read`** takes rows `y0..y1` of each section asked for, one read a section, in file order, and cuts x from
  them. A box several planes deep is read in one pass.

## The header: MRC2014 or DeltaVision

Light microscopes and SIM software write the DeltaVision/Priism variant of the MRC header. It has the id -16224
as an int16 at byte 96 (bytes `a0 c0`) and no `MAP ` at 208. The snippet tells the two apart by that id and
reads three things differently:

| | MRC2014 | DeltaVision (id -16224 at byte 96) |
|---|---|---|
| bytes 40-51 | cell in Å, over mx/my/mz samples (n when m is unset) | pixel spacing in µm (m is 1) |
| `voxel_size_nm` z | left out when the space group is 0 (a stack of images), unless `stack: false` | given, unless `stack: true` |
| sections | nz planes | z × wavelengths × times (int16 at 196 and 180); more than one wavelength or time point is refused at open, naming both |

**The unit is the format's, not the dataset's.** The example's headers say 0.0926, 0.0926, 0.1808 with mx = my =
mz = 1. As MRC2014 that would be 0.009 nm a voxel; the files carry the DeltaVision id, whose spacing is in
micrometres (Bio-Formats reads the same bytes as µm), which gives 92.6 x 92.6 x 180.8 nm for the raw volumes and
61.73 nm laterally for the reconstructions, 1.5 times finer, as the record says. The record leaves the voxel size
open because no document states the unit; a reviewer who does not accept the format's definition as the file
saying so should say so on the pull request, and the binding's voxel size then comes from elsewhere. A voxel size
of 0 in any spatial axis gives `None`.

## Structured illumination raw data (`phases`)

A SIM acquisition stores every z plane several times, once per phase of the illumination pattern, as consecutive
sections: section = z × phases + phase. Read as `zyx` such a file would be a volume three times too deep whose
neighbouring sections are the same plane, and the header's z step would not be the step between them. The
snippet returns it as `czyx` with the phases as c, so z counts planes and has the header's step, and the mean
over c is the plane without the pattern (a `mean` channel recipe).

The count comes from the header when it states it: the software that wrote the example puts the phases at byte
164 (int16), the pattern's directions at 166 and the number of z planes at byte 98. These are not fields the
DeltaVision format defines for every file, so they are used only when the file has the DeltaVision id, one
direction, more than one phase, and phases × planes equal to its sections. All twelve VSI_SR files of the
example fit: the six raw files say 3, 1, 301 (or 151) with 903 (453) sections; their reconstructions say 1, 1,
301 with 301 sections and stay `zyx`. `phases` overrules the header: `1` for the sections as stored, a count for
a file whose header does not state one.

That the phase runs fastest was checked on the pixels of `cell24_20210610_213743/Illum488_Cyc1_Ch1_St4.mrc`:
the correlation of each section with the next, over sections 450..461, is 0.797, 0.790, **0.749**, 0.781, 0.775,
**0.735**, 0.777, 0.780, **0.724**, 0.777, 0.779. It drops between sections 3k+2 and 3k+3 and nowhere else, so
sections 3k, 3k+1, 3k+2 are one plane. The stripes themselves are too faint in these sparse volumes (clathrin
pits) to measure their phase, so which of the three is which phase is not known and does not matter to a reader.

## How the bytes are reached

1. `io.open(url)`. A stored inner zip is read by range inside the outer one; a deflated one raises `NeedsFetch`
   and is staged whole with `io.fetch(url)`. In a job that reads from a cache where a fetch job staged the inner
   zip, `io.open` returns that file.
2. The inner zip's directory is read with `zipfile`, and the member's place from its local header.
3. A **stored** MRC member is read at its offset.
4. A **deflated** MRC member is read in place: a snippet writes nothing outside `io`'s staging, and a 355 MB
   volume is not held in memory either. A deflate stream has no index, so the snippet keeps one in memory:
   while the stream is inflated forwards, a copy of the inflater's state (zlib's `decompressobj.copy()`) is kept
   every 2 MiB of inflated bytes (every 1/1024 of a member longer than 2 GiB). A read starts from the kept state
   before its bytes. So opening the array inflates the 1024-byte header and no more; the first read of a plane
   costs the packed bytes from the furthest point reached so far up to that plane; any later read costs no
   network bytes and at most 2 MiB of inflating. The first pass to reach the member's end compares its length
   and CRC with the zip's directory entry and raises on a difference.

The packed bytes are asked of `io` in runs of 8 MiB while a pass goes on (256 KiB where one starts), so a pass
over a member costs a request per 8 MiB and not one per 1 MiB block: Zenodo limits requests, not bytes. Opening
an array costs about three requests (the inner zip's place, its directory once per job, the member's first
block).

## Choosing params

No param needs `harness describe` or `harness list` (which does not list a zip inside a zip):

- `member`: smoke the binding without it. The error lists the inner zip's MRC files with their sizes, then its
  other members: `params.member is not set in <url>; it is the full name of one MRC in that zip, and its MRC files
  are: 'Demo_Data_for_VSI_SR/Lattice-SIM/08_CCPs_20210610-SUM-clathrin-mEmerald-KI/cell24_20210610_213743/Illum488_Cyc1_Ch1_St4.mrc'
  (236,717,056 B), ...; other members: 'Demo_Data_for_VSI_SR/README.md'`. A name the zip does not hold, or a
  folder, gets the same list. This costs the inner zip's directory (a few kB), not the zip.
- The inner zip in the url: one the outer zip does not hold fails with the outer zip's members.
- `phases`: leave it out. The shape that smoke reports says what the header gave (`czyx` with 3 phases, or
  `zyx`). Set it only for a file known to be SIM raw data whose header does not say so, or `1` to get the stored
  sections; a count that does not divide the sections fails with the section count, the header's three numbers
  and the counts that fit. Give the reason in the binding.
- `stack`: leave it out unless `voxel_size_nm` should lose or gain its z (above). Reason in the binding.

## Known limits

- One MRC per array: no glob, no label conversion (float ids stay floats; `mrc-zip-member-ids-placed-krokicki-286`
  does that for one zip level), no extended-header metadata.
- A deflated member is sequential: the first read of the last plane costs the whole packed member (100 to 330 MB
  in the example), and crops spread over many members cost each of them up to their deepest plane.
- A DeltaVision file of several wavelengths or time points is refused; SIM raw data of several pattern
  directions is not split into them (`phases` can only say how many sections a plane has).
- Modes 3, 4 (complex) and 101, an axis order other than x-fastest, zip methods other than stored and deflate,
  and encrypted members fail at open, naming what was found.
- An MRC that is directly a member of the url's zip (one level) is `mrc-zip-member-ids-placed-krokicki-286`'s.
  This snippet takes a plain zip url with `member` too, but reads a deflated member through the zip instead of
  having the harness extract it.

## Example

`examples/zenodo-14322457-biosr-lls-sim-pairs.yaml`. The outer zip (2,411,791,033 B) holds four stored zips;
`Demo_Data_for_VSI_SR.zip` (1,997,090,057 B) and `Demo_Data_for_3D_IsoRecon.zip` (117,121,730 B) hold 13 MRC
files, all deflated, all with the DeltaVision id, mode 6 or 2, no extended header:

| member (under `Demo_Data_for_VSI_SR/Lattice-SIM/`) | size (packed) | header | array |
|---|---|---|---|
| `08_CCPs_.../cell{24,25,26}_.../Illum488_Cyc1_Ch1_St4.mrc` | 236,717,056 B (102-117 MB) | 256 x 512 x 903, mode 6, 3 phases, 301 planes | `czyx [3, 301, 512, 256]` uint16, 92.6 x 92.6 x 180.8 nm |
| `08_CCPs_.../cell{24,25,26}_.../Illum488_Cyc1_Ch1_St5-wiener0.02-fixk0-Fd.mrc` | 355,075,072 B (331 MB) | 384 x 768 x 301, mode 2 | `zyx [301, 768, 384]` float32, 61.73 x 61.73 x 180.8 nm |
| `16_F-actin_.../cell{24,25,26}-488_.../Illum488_Cyc1_Ch1_St4.mrc` | 118,752,256 B (56-66 MB) | 256 x 512 x 453, mode 6, 3 phases, 151 planes | `czyx [3, 151, 512, 256]` uint16, 92.6 x 92.6 x 390.6 nm |
| `16_F-actin_.../cell{24,25,26}-488_.../Illum488_Cyc1_Ch1_St5-wiener0.02-fixk0-Fd.mrc` | 178,127,872 B (165 MB) | 384 x 768 x 151, mode 2 | `zyx [151, 768, 384]` float32, 61.73 x 61.73 x 390.6 nm |
| `Demo_Data_for_3D_IsoRecon/data/F-actin/rLLSM_488_Cyc1_Ch1_St5.mrc` (in the other zip) | 157,811,712 B (117 MB) | 512 x 512 x 301, mode 6 | `zyx [301, 512, 512]` uint16, 92.6 x 92.6 x 180.8 nm |

The shapes come from the 13 headers, each read through the zips; the record's `shape_varies: false` holds only
within one specimen (the F-actin cells have 151 planes at a 390.6 nm step).

Checked on real data, through this snippet, the harness's loader and `io`:

- `cell24_20210610_213743/Illum488_Cyc1_Ch1_St4.mrc` (clathrin, 102,708,070 B packed) whole: the volume read
  through the snippet as `czyx`, 40 boxes of 256 x 256 at random planes and phases, a box 32 planes deep, and the
  same as `zyx` with `phases: 1`, equal what `zlib` gives for the member's packed bytes inflated in one piece
  (236,717,056 B, the directory's CRC). Values 37..1973, mean 111.0; the three phases have means 111.07, 110.99,
  110.94. The pass to the last plane cost the member's packed bytes once and every read after it none: the 40
  boxes and the deep box take 0.5 s as `zyx` and 2.2 s as `czyx` (where the deep box is 96 sections).
- `cell24_20210610_213743/Illum488_Cyc1_Ch1_St5-wiener0.02-fixk0-Fd.mrc` (a reconstruction, float32): opens as
  `zyx [301, 768, 384]` with 61.73334 x 61.73334 x 180.8 nm, and its first 6 planes and a 256 x 256 box of plane
  3 equal the member's bytes inflated by `zlib` (values -2664.9..17782.5). The other reconstructions and the
  rest of this one were not read: 331 MB each through a host that was refusing most requests.
- The headers of all 13 MRC members (table above), each inflated from the first bytes of its member.
- The errors: without `member`, the twelve MRC files of `Demo_Data_for_VSI_SR.zip` with their sizes and
  `README.md` as the other member; with the draft binding's `data/F-actin/rLLSM_488_Cyc1_Ch1_St5.mrc`, the one
  MRC of `Demo_Data_for_3D_IsoRecon.zip` under its real name; with an inner zip the outer one does not hold, the
  four it holds.

`harness smoke` on the example binding passes with no warning: raw shapes `[3, 301, 512, 256]` (three),
`[3, 151, 512, 256]` (three) and `[301, 512, 512]`, no labels, 14,746,507 B fetched for the two inner zips'
directories, the seven members' first blocks and the patch of raw 0 (34 requests, Zenodo's refusals included).

Not from real data, on files written for the purpose and served by the harness's range server: stored and
deflated inner zips with stored and deflated MRC members (all four combinations, `chunk` access for stored in
stored), each read whole, in random boxes and with stepped and reversed slices against the array written; a
plain zip url; that an open reads under 4 MiB and a pass over 32 MiB takes at most 8 requests; `phases` from the
header, set, overruled with 1, refused when it does not divide, and not taken from a header whose counts do not
account for the sections; big-endian files with and without the machine stamp, an extended header, modes 0 (int8,
IMOD signed and unsigned), 1, 2, 6, 12, unset and unsupported axis orders, MRC2014 and DeltaVision voxel sizes
with and without `stack`, a DeltaVision file of two wavelengths, a file cut short; every error named above; and
a deflated member with a wrong CRC and with bytes that are no deflate stream.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
