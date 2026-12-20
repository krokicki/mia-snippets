# png-targz-suffix-pairs-prefix-i1576

Reads PNG tiles from one gzip-compressed tar archive (`.tar.gz`) that stores each tile as two members whose names
differ only in their ending, an image `<stem>_HE.png` and its mask `<stem>_mask.png`, and that does not store the
two near each other. One array holds the members with one ending, one per z plane; the array bound with the two
endings exchanged holds their partners, plane for plane.

It is for an archive too large to read to its end. A tar.gz has no index, so a member costs every compressed byte
before it. This snippet reads a **prefix** of the archive, its first `scan_mib` MiB, once, and keeps the tiles
whose two members both lie in it. The catalog's other tar.gz readers either take the first N matches of a glob in
archive order (so the first N images and the first N masks are different tiles of equal shape) or read the archive
to its end.

- **URL.** Exactly one per array: the archive's plain URL. The members are chosen by params, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **`suffix`** (required): the ending of the member names this array holds, e.g. `_HE.png`. It is compared with
  the end of the full member name, case kept. What stands before it is the tile's **stem**, folders included
  (`CD3CD20_Lymphocyte/CD3CD20_Lymphocyte_205_130048_067584`). Take it from the record's file listing or
  `path_pattern`.
- **`pair_suffix`** (required): the ending of the partner's name, e.g. `_mask.png`. A member is a plane only when
  the member `stem + pair_suffix` lies in the prefix too. The raw array is bound with `suffix: _HE.png`,
  `pair_suffix: _mask.png` and the label array with the two exchanged; `scan_mib` and `pairs` are the same on
  both. Neither ending may be the ending of the other (a name would then have both).
- **`scan_mib`** (required): how much of the archive is read, in MiB of compressed bytes. Open inflates exactly
  that prefix (the whole archive when it is shorter) and asks `io` for nothing behind it, so it is what a job
  pays: choose it from the job's byte cap, counting once for all arrays of one archive (`io` caches the blocks;
  each array inflates them again, a few seconds per GiB). A member counts when all of its bytes lie in the prefix;
  the member the prefix cuts does not. Where an archive stores its members in no order, the number of tiles with
  both members grows about with the square of the prefix: 21 tiles in the first 1024 MiB of the tested archive
  (4.5 % of it).
- **`pairs`**: the number of tiles the prefix holds, which is the array's z extent. Always needed, and taken
  from the snippet's own error: open without it (or with another number than the scan finds) raises with the
  number of members of each ending in the prefix, how many tiles have both, how many members are left out
  because their partner lies behind the prefix (or nowhere), and the stems of the tiles in z order (the first
  20). The binding states the number so that a reviewer sees how many tiles are read and how many are not, and
  so that an archive or a param that changes does not silently read another set.
- **`channels`** (optional): 0-based indices of the stored samples of a colour member that become the `c` axis,
  in this order. `[0, 1, 2]` reads the colours of an RGBA tile and leaves its alpha out. That is right only
  where alpha says nothing, so each tile read is checked: one whose alpha is not fully opaque (255, or 65535 at
  16 bit) raises instead of handing out the colours of transparent pixels. Without `channels` the `c` axis holds
  every stored sample. Open's error for an index the members do not have lists the samples they store
  (`0 red, 1 green, 2 blue, 3 alpha`). Grey members take no `channels`.

No param needs `harness describe`: the endings come from the record's listing, `scan_mib` from the byte cap, and
`pairs` and the sample names from this snippet's errors.

## What open does

`open_array` opens the archive with `io.open` and inflates the gzip stream from its first byte up to the prefix's
end, through `tarfile` in stream mode. It asks `io` for 1 MiB, then 2, 4, ... up to 32 MiB at a time, never past
`scan_mib`. Of each regular member with one of the two endings it reads the first 26 bytes, the PNG signature and
IHDR (width, height, bit depth, colour type), and no pixels; other members are counted. Then:

- the stems that have both members are sorted as text: that is the z order of both arrays;
- a member name that occurs twice raises;
- the members of the array must all have one height, width, bit depth and colour type (an array has one shape;
  the error lists the kinds with their counts), and a tile's two members one height and width (the error names
  the tile);
- a kept member that is not a PNG, a palette PNG, or one of 1, 2 or 4 bit raises.

The archive is never fetched whole, unless the server has no Range or Content-Length (`NeedsFetch`), where
`io.fetch` stages it, within the job's cap.

## The array

- **Axes.** Grey members: `zyx`. Colour members: `zcyx`, `c` the stored samples in file order (red, green, blue,
  alpha), or those `channels` names. The z axis is kept for one tile too.
- **z is a list of tiles, not depth.** Plane k is the k-th stem; neighbouring planes are unrelated tiles.
- **dtype.** `uint8` for 8 bit members, `uint16` for 16 bit. **Values** are the decoder's (`imagecodecs`),
  unchanged: a mask returns its stored ids.
- **Voxel size.** `None`: a PNG's pHYs chunk describes print size.
- **Access.** `plane`: one member is one z plane, and any region of it costs the whole member. For each member of
  the array the scan keeps a copy of the inflater's state at the 1 MiB step of the archive the member starts in
  (about 40 kB per copy, shared by the members of one step). `read` re-enters the gzip stream there, so a plane
  costs its own member and at most 1 MiB of compressed bytes before it, from `io`'s block cache: no network
  after open. The last decoded member is kept, so the `c` planes of one tile are decoded once.
- **`members`** and **`unpaired`**: the opened array carries the member name of each z plane and the number of
  members of each ending that were left out, as plain attributes for a reader that wants them. The harness does
  not use them.

## Known limits

- The tiles are those of the prefix, not the dataset's: the rest of the archive is not read. Every job pays the
  prefix again (the block cache is per job).
- The snippet cannot compare two arrays. Raw and label hold the same tiles because both scan the same prefix
  with the same two endings; the binding must give both the same `scan_mib` and `pairs` and exchanged endings.
  The harness checks that the shapes agree, and `pairs` that each array found that many tiles.
- Pairing is by name only. That a mask belongs to the image of its stem is the dataset's statement; the README's
  measurement below is for the tested archive.
- One archive, one pair of endings, one size: members of several sizes raise, and there is no param to choose
  among them. An image and a mask in two archives, or paired by anything but a common stem, are not read.
- Palette PNGs and PNGs of 1, 2 or 4 bit raise: the decoder would turn palette indices into colours and rescale
  low bit depths to 0..255, so stored ids would be lost. A tRNS chunk that the decoder turns into an alpha
  sample raises at read.
- Each member is read whole into memory, so this is for tiles, not for large images.
- Only `.tar.gz`; a plain `.tar`, `.tar.bz2` or `.tar.xz` is not read. Trailing bytes behind the last gzip
  stream that are not another gzip stream raise.

## Example

`examples/zenodo-7412529-segpath-cd3cd20-he.yaml`: SegPath anti-CD3/CD20 (lymphocytes), 12,273 H&E tiles (RGBA
`uint8`, 984x984) with their binary lymphocyte masks (grey `uint8`, 0 and 1) in one 23.7 GB tar.gz on Zenodo. The
archive's members are in no order: the mask of the first image it stores (`205_130048_067584`) lies 742 MiB into the tar.
The binding reads the first 1024 MiB, 4.5 % of the archive.

What the prefix holds, from the snippet's error without `pairs` and from reading every plane:

- 555 whole `_HE.png` members and 592 `_mask.png` members, no others. 21 tiles have both; 534 images and 571
  masks have their partner behind the prefix and are left out.
- raw `zcyx` (21, 3, 984, 984) `uint8` with `channels: [0, 1, 2]`, label `zyx` (21, 984, 984) `uint8`. Smoke: ok,
  1,073,741,824 bytes fetched (the prefix, once for both arrays), in 9 to 10 minutes at about 2 MB/s. The first
  array's open is the download; the second scans the cached prefix in 1.5 s, and the 42 planes read in 0.8 s.
- Alpha is 255 in every pixel of all 21 images, so leaving it out drops nothing. The colours span 4..255.
- Every mask holds 0 and 1 only. 13 masks mark lymphocytes on 0.1 % to 16.8 % of the tile; 8 are all 0 (a
  tile without lymphocytes, a 1,019 byte file). Images are 1.6 to 2.2 MB, masks 1 to 36 kB.
- Pairing by stem, checked on the pixels: lymphocyte nuclei are dark in H&E, and the mean grey under a tile's own
  mask is 0.55 to 0.88 of the mean beside it (13 tiles, mean 0.71), against 0.88 to 1.05 (mean 0.97) under the
  mask of the next tile in z order.

The tiles, in z order (stems under `CD3CD20_Lymphocyte/CD3CD20_Lymphocyte_`): `124_052224_052224`,
`135_035840_066560`, `155_156672_023552`, `167_054272_047104`, `168_084992_083968`, `172_038912_046080`,
`180_052224_018432`, `184_056320_032768`, `205_031744_077824`, `205_114688_074752`, `205_130048_067584`,
`205_131072_066560`, `216_068608_073728`, `217_055296_016384`, `217_056320_083968`, `222_086016_049152`,
`222_106496_020480`, `222_142336_076800`, `255_104448_051200`, `275_044032_023552`, `275_082944_078848`. Plane
10 is the tile the issue's draft binding read by name; its mask is 5.47 % lymphocytes, as measured there.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
