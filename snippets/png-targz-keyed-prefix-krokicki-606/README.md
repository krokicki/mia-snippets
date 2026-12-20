# png-targz-keyed-prefix-krokicki-606

Reads grey PNG patches that a gzip-compressed tar archive stores as several files each (one per channel, one
per mask), **apart and in no order**, and of which a job can afford only a prefix of the archive. The files
are grouped into patches by a key taken from their names, and every array presents **only the patches that
have all the files the binding asks for within the prefix**, in key order. So plane k of a label is the mask
of plane k of its raw, whatever order the archive has.

`image-targz-glob` with `count` takes the first matches of each array's own glob, which in such an archive
are different patches for the raw and for each mask; it compares only their number. This snippet compares
the keys.

- **URL.** Exactly one per array: the archive's plain URL. The members are named by params, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **`key`** (needed): a regular expression (Python `re`, searched in each member's full name, folders
  included) whose group or groups match what the files of one patch share; without a group, the whole match.
  For `<slide>/<slide> [x=46336, y=33536, w=256, h=256, mode=raw, channel=H3342].png` and
  `... [x=46336, y=33536, w=256, h=256, mode=mask, channel=CD3, mask_type=cells].png` it is `^(.*), mode=`:
  the folder, the slide and `[x, y, w, h`. Members it does not match are passed over (here the per-patch
  `.json`, whose name has no `, mode=`). A regular expression, not a glob, because such names hold `[` and
  `]`, which `fnmatch` reads as a character class. Groups may not lie inside one another.
- **A file's kind** is its name with the key's parts replaced by `*`: `*, mode=raw, channel=H3342].png`,
  `*, mode=mask, channel=CD3, mask_type=cells].png`. With two groups, `^([^/]+)/[^/]+/(t\d+)\.png$` gives
  `*/raw/*.png` and `*/mask/*.png`. Kinds are compared as whole strings; the `*` is not a wildcard.
- **`files`** (needed): the kind this array presents, as one string (`zyx`), or a list of kinds presented as
  channels in the listed order (`zcyx`).
- **`require`** (optional): the kinds a patch must have besides the array's own `files`. An array presents
  the patches that hold every kind of `files` and `require`. **Arrays pair when the union of `files` and
  `require` is the same in each of them, with the same `key` and `prefix_bytes`**: a raw names its labels'
  kinds in `require`, a label its raw's and the other labels'. The snippet cannot see the other arrays of a
  binding, so this is the binding's to keep, and its `reasons` say so.
- **`prefix_bytes`** (optional): how many compressed bytes of the archive are read, from its first. A member
  counts when its data ends within what those bytes inflate to; a member the prefix ends inside does not.
  Without it the archive is read to its end.
- **Choosing them without any other tool.** Bind the URL with no params: `open_array` fails and `harness
  smoke` shows the names of the archive's first files (from its first 1 MiB), from which `key` is written.
  Bind `key` and `prefix_bytes` without `files`: the error lists every kind the prefix holds with its number
  of files, spelled as `files` and `require` take them, and the number of patches. A kind the prefix does
  not hold, or a set of kinds no patch has whole, fails with the same list.
- **Plane order.** By key, digit runs compared as numbers (`x=9984` before `x=10240`), a folder or slide
  name first where the key starts with it. The opened array carries `keys`, the key of each plane (the
  groups joined by a space), and `files`: two arrays hold the same patches exactly when their `keys` are
  equal. The harness does not read them; a test does.
- **Axes, type, size.** `zyx`, or `zcyx` for a list of `files`; always a z axis, also for one patch. uint8
  or uint16 as stored: no value is rescaled or thresholded (a 0/255 mask reads as 0 and 255). Every file's
  PNG header is read as the scan passes it, so the size and type of all planes are known at open and no
  file is first met at `read`. Only grey PNGs of 8 or 16 bits, all of one height and width, are read: files
  of another size or colour type among those presented fail at open with the sizes, types and numbers
  found, and a `key` that matches one size only (`w=256, h=256` inside the group) leaves the others out.
  Two files with one key and kind fail at open. `voxel_size_nm` is None (a PNG states none).
- **Access is `plane`**: a region costs its member (one channel of one patch), decoded whole.

## What it costs

A tar.gz has no index and cannot be read by range. The prefix is inflated once per job at open, by range
requests of up to 32 MiB (four connections), and is what every job pays: `prefix_bytes` rounded up to
`io`'s 1 MiB block. It must fit the job's byte cap. The scan keeps no pixels; it keeps each matched member's
place and header, and a copy of the inflater's state at each 1 MiB step, so a plane read later re-enters the
stream there and costs its member and at most 1 MiB before it, from the block cache. One scan serves all
arrays of a job that share url, `key` and `prefix_bytes`. It holds in memory one inflater state (its 32 kB
window and tables) per MiB of prefix and the name of every matched member.

**The number of whole patches is steep in the prefix.** Where a folder's files lie in no order, a file is
within the prefix with probability f, the prefix's share of the folder, and a patch has all k kinds asked
for with probability f^k. So few kinds and a short prefix give many patches of few files, and many kinds
need most of a folder. Measured on S-BIAD605's `patches.tar.gz` (75,052,536,335 bytes; its first folder,
ICAIRD1007, holds at least 84,487 patches of 10 files, by the share of each kind seen in about 9 GB), whole
patches by prefix:

| `prefix_bytes` | H3342 + Hoechst mask (2 kinds) | the four raw channels (4) | H3342 + the four masks (5) | four raw + four masks (8) |
|---|---|---|---|---|
| 250,000,000 | 43 | 0 | 0 | 0 |
| 500,000,000 | 224 | 0 | 0 | 0 |
| 1,000,000,000 | 930 | 11 | 1 | 0 |
| 1,500,000,000 | 2,100 | 58 | 8 | 0 |
| 2,000,000,000 | 3,651 | 168 | 24 | 0 |
| 2,500,000,000 | 5,708 | 390 | 94 | 2 |
| 3,000,000,000 | 8,279 | 785 | 233 | 10 |

The first 3,000,000,000 bytes hold 269,659 files of 84,487 different patches, about 26,900 of each kind
(f = 0.32), all 256x256 8-bit grey and all of the first folder. Inflating 850 MiB of it and reading its
headers took 23 s beside the download. `harness` commands clear the job's block cache when they end, so
each job downloads the prefix again; from this host that was 1 to 1.5 MB/s with dropped connections when
this was written.

The first 99 MB hold 9,315 files of 8,863 different patches, and no patch with more than three of its
files: a short prefix is paired files of few kinds, or nothing.

## Limits

- Grey PNG only, one size per array; no JPEG, no palette, no colour.
- The patches presented are those of the prefix, not the dataset's: with a prefix inside the archive's
  first folder they all come from that folder (one slide).
- A server without Range or Content-Length (`NeedsFetch`) has the archive fetched whole, which a large
  archive's job cannot afford.
- The pairing across arrays rests on the binding giving each the same `key`, `prefix_bytes` and union of
  `files` and `require`; an array with another union holds other patches, and the harness then sees only
  whether the numbers of planes agree.
