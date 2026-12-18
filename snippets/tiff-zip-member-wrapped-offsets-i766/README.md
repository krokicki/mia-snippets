# tiff-zip-member-wrapped-offsets-i766

Reads one TIFF stack (multi-page or single page) that is a member of a zip, `<zip url>::<member>`, with
`tifffile`, where the zip may be **longer than 4 GiB and written without zip64 records**. Exactly one URL per
array; no globs.

Why it exists: in `bbbc046-filodata3d-synthetic-filopodia` the three zips of the phospho-defective phenotype,
`PD-ID450.zip` (7,388,243,559 B), `PD-ID451.zip` (9,804,754,771 B) and `PD-ID452.zip` (8,525,717,381 B), were
written by macOS Archive Utility, which never writes zip64 records. A zip without them states every member's
place in 32 bits, so each place past 4 GiB has wrapped: the directory holds `true offset mod 2^32`. Python's
`zipfile`, through which `io` reads a zip's directory, sees that the directory itself is not where the end record
says, and adds that one difference (2^32 or 2 x 2^32 here) to every member. Members in the zip's last 4 GiB are
then found; every other one is looked for 4 or 8 GiB too far: `416 Requested Range Not Satisfiable` past the end
of the zip, or no local file header at a byte in the middle of another member. That is what
`tiff-zip-member-i566` and `tiff-nested-zip-member-krokicki-241` met. The members are deflated as well, so
`io.fetch` of a member, which rests on the same directory, cannot stage them either.

## What it reads

- **The zip, by range.** The snippet opens the zip's own url with `io.open` and reads its central directory
  itself: the end record from the zip's last bytes, a zip64 end record where there is one, then the entries.
  All bytes come through `io`: its cap, host check and validators apply, and provenance names the zip and the
  member as for any `<zip url>::<member>`.
- **Where the directory is.** Without zip64 records the directory ends where the end record starts, so it
  starts at `end record - directory length`. That place minus the place the end record states must be a multiple
  of 2^32: 0 for an ordinary zip, `n` times 2^32 for one that has passed 4 GiB `n` times. Anything else (data
  before the zip, a damaged end record) is refused with both numbers.
- **Where a member is.** Its stated place plus `k` times 2^32, `0 <= k <= n`. The first `k` tried comes from
  the members before it in the directory: a zip's members lie in the order of its directory, each behind the one
  before, so the least `k` that puts a member behind its predecessor's data is the likely one. It is accepted
  only when the 30 bytes at that place are a local file header (`PK\3\4`) followed by the member's own name, with
  the directory's method and, where the header states them, its CRC and sizes, and the data fits before the
  directory. Otherwise the other `k` are tried in order. When none fits, the error names the stated place and
  every byte that was looked at. An ordinary zip and a zip64 one have one place to look at: the stated one.
- **The member.** A stored member is read at its place by range (`access: plane`): the TIFF header, the IFDs
  and the pages asked for. A deflated one is inflated in place (`access: file`): a deflate stream has no index,
  so the first pass over it (tifffile walking the IFDs at open; a plain multi-page TIFF has one per page, spread
  through the file) keeps a copy of the inflater's state every 2 MiB of inflated bytes, and a later read starts
  from the copy before the bytes it needs. A page then costs its own bytes and at most one such step; neither
  the packed nor the inflated member is held in memory or written anywhere. The first pass that reaches the
  member's end checks its length and CRC-32 against the directory entry.
- **A failed read is not a short file.** tifffile takes an `OSError` met while it walks a file's IFDs for the
  end of the file and presents the pages it has. The snippet keeps the first error a read of the member raises
  (a CRC that does not match, a deflate stream that ends early, a transport error) and raises it after the open
  and after each page, so that a damaged member is an error and never a shorter stack.
- **Axes.** tifffile's `series[0].axes`, mapped to `czyx`: `Z`/`Q`/`I` -> `z`, `C`/`S` -> `c`, `Y`, `X`.
  Size-1 axes other than y/x are dropped; the native order is kept. A plain multi-page TIFF (tifffile `IYX`) is
  `zyx`. Any other axis (`T`, ...) fails at open, asking for `params.axes`.
- **dtype.** The file's own. **Voxel size.** OME `PhysicalSize{X,Y,Z}` or ImageJ `unit` + `X/YResolution` +
  `spacing`; otherwise `None` (a plain TIFF's resolution tags describe print size).
- **What the zip offers.** A url without a member, or a member the zip does not hold, fails with the zip's TIFF
  files listed folder by folder, each folder with the number of its files, their sizes and its first and last
  name, e.g. `PD-ID451-AR-8/factor-1.00/: 30 (4,482,056 to 4,503,712 B): 'img_t000.tif' .. 'img_t029.tif'`,
  then its other members. macOS sidecars (`__MACOSX/`, `._*`) are left out. A member's name is the folder and
  the file name together.

## Params

- `axes` (optional): one `czyx` letter per axis of tifffile's series after its size-1 axes other than y/x are
  dropped, in tifffile's order. Use it only when the file's own axes are wrong (a plain multi-page TIFF whose
  pages are channels: `cyx`), and give the reason in the binding. A wrong number of letters fails at open with
  the file's axes and shape, which is how it is chosen: no other tool is needed.

The member is part of the url, not a param. `harness list <zip url>` names a wrapped zip's members rightly
(names and sizes are not affected by the wrap, only places), and so does this snippet's error.

## Known limits

- **One member is one array.** Time frames are files here (`img_t000.tif` .. `img_t029.tif`), and a frame is
  not a plane of a z axis, so the snippet takes no glob: a binding names each volume it wants. For the dataset
  that is 9 x 4 x 5 x 30 raws at most; which subset to bind is the binding's decision.
- **Nothing is put in the dataset cache.** The zip is read by range into the job's blocks, so a job without the
  zip's host (a stage from the raw cache) reads nothing unless the whole zip is in the cache. `harness fetch` of
  such a binding asks `io.fetch` for each member url and so fails for the members of a wrapped zip that this
  snippet exists for; the snippet cannot change what `fetch` does with a url.
- Range reads come in `io`'s 1 MiB blocks, so opening a deflated plain multi-page TIFF fetches all of its packed
  bytes (26 to 35 MB for an anisotropy-ratio-1 image here), and a small member costs up to two blocks.
- A member of 4 GiB or more in a zip without zip64 records has wrapped sizes too; the snippet does not restore
  those. A deflated one then fails its length check, a stored one reads short.
- Two members of one name whose places differ by a multiple of 2^32 and whose local headers state no CRC cannot
  be told apart by their headers; the first is taken, and a deflated one is caught by its CRC.
- A stored member's CRC is not checked (it is read by range, as `io` reads one).
- The TIFF Orientation tag is not applied: a file whose tag says its rows or columns are stored in another order
  than from the top left (values 2 to 8) is refused at open, never presented mirrored against its pair.
- One page per plane: a stack stored behind a single IFD (ImageJ over 4 GiB) is refused. Only `series[0]`. A
  page is decoded whole, also for a small region; the last page decoded is kept.
- No `channel`, `z_first`/`z_last`, `dtype` or other params of `tiff-zip-member-box-i733`. A Zeiss LSM's
  `VoxelSize*` are not read. Multi-disk zips, encrypted members and methods other than stored and deflate are
  refused, the last naming the method.

## Example

`examples/bbbc046-filodata3d-synthetic-filopodia.yaml`: 13 raws, each one time frame of one sequence at one
anisotropy ratio and noise factor, with its mask (`<seq>-AR-<ar>/mask_tNNN.tif`, the same shape). 12 pairs are
read by this snippet from the eight flat zips; `OE-ID350.zip`, a zip of four ordinary zips, by
`tiff-nested-zip-member-krokicki-241`. Every file is a plain multi-page TIFF, LZW, uint16, no Orientation tag
other than 1, no voxel size; every member is deflated (zip method 8, sizes in a data descriptor).

| raw | zip (length, 4 GiB passed) | member | shape zyx | place of raw: stated + k x 2^32 | of its mask |
|---|---|---|---|---|---|
| 0 | WT-ID550 (1.2 GB, 0) | AR-8/factor-1.00/img_t000 | 17x146x143 | k 0 | k 0 |
| 1 | WT-ID551 (1.4 GB, 0) | AR-8/factor-1.00/img_t001 | 16x146x167 | k 0 | k 0 |
| 2 | WT-ID551 | AR-1/factor-1.00/img_t029 | 129x146x167 | k 0 | k 0 |
| 3 | WT-ID552 (1.3 GB, 0) | AR-8/factor-1.00/img_t000 | 18x150x143 | k 0 | k 0 |
| 4 | OE-ID351 (1.8 GB, 0) | AR-8/factor-1.00/img_t000 | 19x166x170 | k 0 | k 0 |
| 5 | OE-ID352 (2.3 GB, 0) | AR-8/factor-1.00/img_t000 | 22x179x174 | k 0 | k 0 |
| 6 | OE-ID350 (nested) | AR-8/factor-1.00/img_t000 | 21x179x196 | (krokicki-241) | |
| 7 | PD-ID450 (7.4 GB, 1) | AR-1/factor-0.25/img_t029 | 323x216x255 | 3,502,240,900, k 0 | 732,664,976, k 1 |
| 8 | PD-ID450 | AR-8/factor-1.00/img_t000 | 40x216x255 | 3,174,406,329, k 0 | 3,158,040,875, k 0 |
| 9 | PD-ID451 (9.8 GB, 2) | AR-4/factor-1.00/img_t010 | 76x310x252 | 654,139,759, k 0 | 784,744,172, k 0 |
| 10 | PD-ID451 | AR-1/factor-1.00/img_t005 | 304x310x252 | 2,312,747,437, k 1 | 2,765,796,317, k 1 |
| 11 | PD-ID451 | AR-8/factor-1.00/img_t000 | 38x310x252 | 844,522,366, k 2 | 822,618,241, k 2 |
| 12 | PD-ID452 (8.5 GB, 1) | AR-8/factor-1.00/img_t000 | 36x283x250 | 492,662,134, k 1 | 473,814,914, k 1 |

Raws 7 and 8 are the two members the issue names as failing. Both lie in PD-ID450.zip's first 4 GiB, where the
harness's directory puts them 2^32 too far; the members that did open for the match (`PD-ID450-AR-1/mask_t029.tif`,
`.../factor-1.00/img_t000.tif`) lie in its last, at k 1. Along the 1553 entries of each PD zip's directory the
stated places fall once (PD-ID450, PD-ID452) or twice (PD-ID451). In all eight flat zips the places guessed
from that order rise from entry to entry, and the last member so placed ends 32 bytes before the directory
(its header's extra field and its data descriptor): the members tile the zip as guessed. For each of the 24
members read here the first place tried held its header.

What was checked on the real files, through the harness's loader and `io`:

- **Every array against an independent read.** Each of the 24 arrays this snippet presents, read whole, equals
  what Python's `zipfile` and `tifffile` make of the member once `zipfile`'s header offset for it is set to the
  one place (of stated + 0, 1, 2 times 2^32) at which `zipfile` accepts it; `zipfile` checks the local header's
  name there and the CRC-32 of what it inflates. That place is the one this snippet found, for all 24. A plane
  box and a stepped run of planes of each array equal the same cut of that read.
- **Masks on their raws.** For all 12 pairs the raw's mean inside the mask is 1.16 to 1.63 times its mean
  outside (e.g. raw 11: 834 against 516), and higher than with the mask turned over in z, y or x (682 to 761
  there), so the pairs lie on each other as stored. Mask values are 0, 50 (the cell body) and 100, 101, 200, ... (the
  branches).
- **`harness smoke`** of the example binding: `ok: true`, no warnings, no errors; raw and label shapes equal
  pair by pair, as in the table; 287,937,953 B fetched for the 26 arrays.
- **`harness crop --n 8 --size 128`**, then `harness verify` and `harness preview`: 8 crops made, none rejected
  for content (7 from raw 11, the member at k 2, one from raw 10). Three overlays were looked at: the outlines
  lie on the edge of the cell body and a filopodium leaving it (two crops) and round a filopodium's bright
  cross-section (one). `verify` finds one thing on each crop, `crop.json has no licence`: the record block
  of the issue carries no licence, which is not this snippet's to give.

Not from real data, on zips written for the purpose and served by the harness's range server (a zip over 4 GiB
as a sparse body: its pieces at their places, zeros between): an 8 GiB zip without zip64 records with stored
and deflated members in each of its three windows, with and without data descriptors, one whose header lies in
one window and whose data in the next, each equal to what was written, for under 16 MiB fetched; the same zip
with its directory in reverse order and a comment behind its end record; a stated place that holds other
members' headers at k 0 and k 1; no header at any place (the error names the bytes looked at, and the zip's
other member still opens); the same members with zip64 records, and a zip64 zip written by `zipfile`; ordinary
stored and deflated zips, with whole, boxed, stepped, reversed and empty reads; a stored member read for the
blocks of its plane; a 24 MiB deflated member read out of order, with at least 8 inflater states kept and its
CRC summed; the same member damaged in its data (the open raises the CRC or stream error instead of presenting
a shorter stack); a directory that is not at a multiple of 2^32 from its stated place; a file that is no zip;
a missing member, a folder, a glob and a url without a member (the listing above); a member that is no TIFF;
`axes` right and wrong; an OME voxel size and an ImageJ one; an Orientation tag of 4, a `TZYX` stack, an
encrypted member and a bzip2 one, each refused.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
