# tiff-zip-member-int-threshold-i1468

Reads one TIFF stack (multi-page or single page; plain, ImageJ or OME) with `tifffile`, from a zip member
(`<zip url>::<member>`) or a plain URL, fetching only that file. Without params the array is the file as stored.
With `threshold`, an integer stack is presented as a binary mask: `uint8`, **1 where the stored value is at
least `threshold`, 0 elsewhere**. Exactly one URL per array; no globs.

Why it exists: the 24 vessels masks of `zenodo-14029574-liver-tubular-networks-3d` are 0/255 masks that the
deposit's `Macro_iso_scale.ijm` rescaled in z by 1.846 with bilinear interpolation, so their edges hold
in-between greys (49 to 62 distinct values per file, 0.9 % to 5.6 % of its voxels). They are binary masks again
at half the scale, vessel where the stored value is >= 128. No snippet did that in a few params:
`tiff-zip-member-threshold-i982` cuts floating point probability maps between 0 and 1 and refuses an integer
file, `tiff-zip-member-channel-values-i762` needs a `values` map of all 256 uint8 values on each label (about 64
KB of binding for 24 labels) and raises on a value the map leaves out, and `tiff-zip-member-background-i679`
returns the greys as stored. This one reads the file as `tiff-zip-member-background-i679` does and adds the cut.

## What it reads

- **Access.** A stored zip member, or a plain file on a server that honours Range, is opened with `io.open`
  (`access: plane`): the TIFF header, the IFDs and the rows a read asks for are fetched. A deflated member
  raises `NeedsFetch`, and the snippet stages that member with `io.fetch(<zip url>::<member>)` (`access: file`):
  the zip's directory and the member's own compressed bytes, nothing else of the zip. `open_array` reads headers
  only (for a deflated member that means the member is staged at open).
- **Axes.** tifffile's `series[0].axes`, mapped to `czyx`: `Z`/`Q`/`I` → `z` (the pages of a plain multi-page
  TIFF are z), `C`/`S` → `c`, `Y`, `X`. Size-1 axes other than y/x are dropped and the file's order is kept (an
  RGB stack is `zyxc`). Any other axis (`T`, ...) fails at open, naming the file's axes and shape and asking for
  `axes`.
- **dtype.** The file's without `threshold`; `uint8` holding 0 and 1 with it.
- **The mask.** `stored >= threshold`, compared in the stored integer type (the threshold is checked to be a
  value of it), on the region a read returns. Nothing is scaled, smoothed, filled or inverted, and no value
  is refused: every stored value falls on one side of the cut.
- **Voxel size**, as the file states it: OME `PhysicalSize{X,Y,Z}` with their units; or the `key=value` lines
  of the first page's first ImageDescription, `unit` (nm, um/µm/micron/micrometer, mm) as the unit of
  `XResolution`/`YResolution` in pixels per that unit and `spacing` as the distance between planes, which is
  how ImageJ writes its calibration. A file that names no length unit (`pixel`, or no `unit` line) has
  `voxel_size_nm: null`; none is invented.
- **Reads.** A read takes the planes its region names. A page stored as plain rows one after another
  (uncompressed, not tiled, strips contiguous) is read from the first row asked for to the last, by offset; any
  other page (compressed, tiled, strips apart, samples stored apart) is decoded whole by tifffile and cut.

## Params

Both optional.

- `threshold` (labels only): an integer stored value `t`. The array is `uint8`, 1 where the stored value is
  `>= t` and 0 elsewhere. Without it the file is returned as stored.

  **How to choose it**, with no other tool:
  - Set it on a mask that is two-valued by its making and holds in-between greys at its edges because it was
    resampled with interpolation afterwards (rescaled, rotated, registered). `t` is then half the scale the mask
    was written on, rounded up: 128 for a 0/255 mask, 32768 for 0/65535. Name the evidence in `reasons`: what
    resampled the mask (here the deposit's macro) and what the file stores.
  - What the file stores comes from this snippet's own error: bind the label with a threshold that no mask
    comes of, **`threshold: 0`** for an unsigned file, and `harness smoke` fails at open with the values counted
    on up to 16 planes spread through the stack, each with its pixels and the share of all pixels at or above
    it, which is the foreground a threshold there gives:

    ```
    params.threshold 0: every uint8 value is >= 0, so the mask would be 1 everywhere. A threshold for this file
    lies in 1..255; it is an integer stored value t: ... The file (uint8, zyx (92, 500, 500)) stores 28 values
    from 0 to 255 on its 92 planes (16 of them, evenly spaced read); each with its pixels and the share of all
    pixels that hold it or more, which a threshold at it makes 1:
      0: 3676267 pixels (91.91%), 100.00% at or above
      1: 1 pixels (0.00%), 8.09% at or above
      3: 4040 pixels (0.10%), 8.09% at or above
      14: 7653 pixels (0.19%), 7.99% at or above
      ...
      119: 4710 pixels (0.12%), 6.73% at or above
      136: 3860 pixels (0.10%), 6.62% at or above
      ...
      252: 4532 pixels (0.11%), 5.32% at or above
      255: 208399 pixels (5.21%), 5.21% at or above
    ```

    (`vessels/training_data/masks/patchvolume_000.tif`; the message is one line up to the list and is wrapped
    and cut here.)

    A resampled two-valued mask shows as two values that hold nearly all pixels (the two ends) and a thin,
    even spread between them. A file with more than 128 values is summarised by five percentiles instead: so
    many values are intensities or ids, and no threshold makes a mask of those.
  - Where the in-between values are something else (a probability or a confidence stored as 0..255, a distance
    map), `t` is the cutoff the dataset's authors state, quoted in `reasons`; without one there is no mask to
    bind.
  - Leave it out for raw images, for masks that already hold two values (0/255 as stored is a binary label to
    the harness), and for instance or class ids.

  After a binding is written, `harness describe --binding` gives each mask's `fraction_nonzero` and `ids` on a
  few planes: one id, and a fraction near the share the listing gave.

  It fails at open, naming the file's axes, shape and dtype, when the file is of a floating point type
  (`tiff-zip-member-threshold-i982` cuts those) or 1-bit (a mask already), and when `t` is not an integer
  (`0.5`, `128.0`, `'128'`, `true`). A `t` that no mask comes of, the dtype's lowest value (every voxel
  reaches it) or one outside the dtype's range, fails with the range that fits and the listing above.
- `axes`: one `czyx` letter per axis of tifffile's series after the size-1 non-y/x axes are dropped, in
  tifffile's order. Use it only when the file's own axes are wrong or do not map (the pages of a plain
  multi-page TIFF are channels: `cyx`; an ImageJ time series whose frames are planes: `zyx`), and give the
  reason in the binding. A wrong number of letters, or axes that do not map without it, fail at open with the
  file's axes and shape.

A member the zip does not have fails at open with what the zip offers: the TIFFs of the member's folder, or,
when that folder holds none, every folder of the zip with its number of files and one name. macOS `._<name>`
members are left out of the list.

No param needs `harness describe`'s format parsers: `threshold` comes from the record and from this snippet's
listing, `axes` and member names from this snippet's errors.

## Known limits

- `>=`, not `>`, and one cut for the whole array with foreground above it. No inverted mask (`<`), no band
  between two values, no hysteresis, no per-channel cut; connected components are not a reader's work.
- The cut does not undo the interpolation: a mask rescaled bilinearly and cut at half is the rescaled shape
  to within half a voxel at its edges, not the mask as it was drawn.
- Nothing checks that the file is a mask: `threshold` on a raw image cuts its intensities. The listing is
  there to look before binding.
- The listing counts up to 16 planes (and at most 64 MiB of stored bytes, never less than one plane), not
  the whole file; a value that occurs only on other planes is not listed. For a file read by range each
  counted plane is fetched.
- A deflated member is staged whole, however large (deflate has no way in but from its start).
- A server that cannot serve ranges of the zip cannot serve one member either: `io.fetch` of the member raises
  `NeedsFetch`, and the dataset needs a snippet that stages the zip.
- The TIFF Orientation tag is not applied. A file whose tag says its rows or columns are stored in another
  order than from the top left (values 2 to 8) is refused at open.
- A stack with one IFD for all its planes (ImageJ over 4 GiB) is refused at open.
- Only `series[0]`; pyramid levels and other series are ignored. No choice of one channel, no `background`
  id (`tiff-zip-member-background-i679`), no dtype conversion.
- A generic multi-page TIFF makes tifffile walk every IFD at open.
- Voxel size units other than nm, µm and mm are treated as unknown.

## Example

`examples/zenodo-14029574-liver-tubular-networks-3d.yaml`: all 33 volumes of Zenodo record 14029574 with their
masks, 66 arrays, every member deflated and staged whole (`access: file`). Every array is read by this snippet;
only the 24 vessels labels carry a param.

| arrays | members | stored | array |
|---|---|---|---|
| raw 0-8 | `{BC,Sinusoids,Sinusoids_filled}.zip::*/{training,test}_data/images/img{1,2,3}.tif` | uint16, tifffile axes `ZYX` | `zyx` [200, 1280, 720], [240, 1400, 720], [240, 1400, 750], uint16, as stored |
| label 0-8 | the same under `masks/` | uint8, 0 and 255 | the same shapes, uint8, as stored |
| raw 9-32 | `vessels.zip::vessels/{training,test}_data/images/patchvolume_*.tif` | uint16, `ZYX` | `zyx` [92, 500, 500], uint16, as stored |
| label 9-32 | the same under `masks/` | uint8, 0, 255 and greys between | `zyx` [92, 500, 500], uint8 0/1, `threshold: 128` |

No file states a length unit, so every array has `voxel_size_nm: null`.

`harness smoke` on the example binding:

```json
{"ok": true, "shapes": {"raw": [[200, 1280, 720], [240, 1400, 720], [240, 1400, 750], "... (x3)", [92, 500, 500], "... (x24)"],
 "labels": ["the same 33 shapes"]}, "warnings": [], "errors": [], "bytes_fetched": 7283299}
```

`bytes_fetched` is that of a second run on the job's cache. The first run was stopped by this job's one-hour
limit on a command while it opened the last arrays, with 2,600,590,589 B fetched of the deposit's
2,608,273,698 B: Zenodo answered most requests with 429 and the harness waited each out. The second run found
the staged members and finished in five minutes.

What else was checked on the real files, through this snippet and the harness's loader and `io`:

- All 24 vessels masks read whole, with `threshold: 128` and without. Each mask equals `stored >= 128` computed
  from the stored stack and holds 0 and 1 only; 40 random regions of each (boxes up to 8 planes deep, with
  steps, and single planes) equal the same index of the whole mask.
- What the vessels masks store: 49 to 62 distinct values per file; 0 on 76.7 % to 96.8 % of the voxels, 255 on
  2.3 % to 18.6 %, and the greys between on 0.9 % to 5.6 %. No file holds 127 or 128 (`patchvolume_000` holds
  125 and 130 next to them), so `> 127` and `>= 128` give the same masks. Foreground at 128 is 2.8 % to 20.7 %
  of a volume: `patchvolume_000` 0.059 to 0.080 per plane, test `010` 0.111 to 0.130, test `023` 0.151 to
  0.189 (the issue measured 0.059-0.080, 0.113-0.122 and 0.151-0.189 on a few planes).
- Against the raws: in every one of the 24 pairs the raw is brighter inside the mask than outside it (mean
  13.4 against 1.6 on `patchvolume_000`, 57.4 against 7.8 on test `003`; the smallest ratio is 1.9, on
  training `008`), so the masks lie on the vessels and nothing is shifted or turned between the two.
- The 9 liver masks hold 0 and 255 only on five planes spread through each (nonzero 3.5 % to 4.2 % for BC,
  13.3 % to 17.4 % for Sinusoids, 21.8 % to 27.8 % for Sinusoids_filled), so they need no threshold.
- Errors on the real files: `threshold: 0` and `threshold: 256` on a vessels mask give the listing above;
  `threshold: 0.5` names the file's axes, shape and dtype; `threshold: 0` on a vessels raw gives the short
  form (`stores 245 values from 0 to 245 ... p1 0, p25 1, p50 1, p75 2, p99 23`); a member that does not exist
  (`.../masks/patchvolume_099.tif`) lists the five TIFFs of its folder.
- `harness crop --n 8` on the example binding: 8 crops made, none rejected (all eight drawn from Sinusoids
  test `img2`). `harness verify` finds one thing on each, `crop.json has no licence`: the record block of the
  issue carries no licence, which is not this snippet's to give.
- The thresholded labels through the harness, on a binding of two vessels pairs (training `000`, test `023`):
  `harness describe --binding --planes 5` finds one id, 1, on every plane, with `fraction_nonzero` 0.059 to
  0.080 (`000`) and 0.151 to 0.189 (`023`); `harness crop --n 4` makes 4 crops (all from `023`, two placed on
  annotation), none rejected, and in the overlay looked at the outlines run along the vessels of the raw.

Not from real data, on files written for the purpose and served by the harness's range server: stored and
deflated members and plain URLs; uncompressed, big-endian, zlib, several-strip and tiled pages; uint8, int8,
int16, uint16 and uint32 with the values just below, at and above the threshold; thresholds that are not
integers, at the dtype's lowest value and outside its range; a float and a 1-bit file with `threshold` and a
float file without; single pages and RGB stacks; `axes`; ints, steps, reversed and empty slices; a 256-row box
of a 4 MiB page of a plain URL (at most 4 MiB of a 12 MiB file fetched); one member of a zip fetched without
the rest; the listing on 16 of 200 planes; the Orientation refusal; missing members.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
