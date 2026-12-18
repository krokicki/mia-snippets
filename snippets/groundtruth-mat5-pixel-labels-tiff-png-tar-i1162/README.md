# groundtruth-mat5-pixel-labels-tiff-png-tar-i1162

Reads the labelled set of a MATLAB Image Labeler session that was packed into one plain, uncompressed tar: the
images (single-page grey TIFFs) and their pixel-label masks (grey PNGs), paired by the session's `groundTruth`
object, which is a MAT-file in the same tar. One pair is one z plane (`zyx`). `array: image` gives the images,
for a raw array; `array: label` gives the masks, a label array of semantic ids. Two arrays with the same
`ground_truth`, `size` and `start` pair plane for plane.

Written for `seg.tar` of Zenodo record 17063876 (SEM images of mammal guard hairs): 1144 pairs, the masks named
`Label_<n>.png` and the images `<species>/<part>_<n>.Tif`, so that no name says which mask belongs to which
image, and the tar holds neither in a useful order (its first mask is `Label_640.png`).

## What is decoded

- **The `groundTruth` object.** A v5 MAT-file (`save -v7` and older) keeps a class object's properties in its
  subsystem element (MCOS). This snippet decodes that element with numpy and zlib and takes the one struct the
  object saves:
  - `DataSource.Source{k}`: the path of image k;
  - `LabelData(k).PixelLabelData`: the path of the mask of image k (empty when image k was not labelled: that
    image is then no plane of either array);
  - `LabelDefinitions(j).Name` and `.PixelLabelID`: the class of each mask value.

  The pairing is that of the object: pair k is image k with mask k. Plane order is the object's order.
- **From a path to a tar member.** The paths are those of the machine the labelling was done on
  (`/home/lzh/hair/seg_pic_label/hair_202407_per15/badger/abd_005.Tif`). Each path is taken below the folder
  that all the image and mask paths share (`hair_202407_per15/badger/abd_005.Tif`,
  `PixelLabelData_1/Label_1.png`), and its file is the tar member whose name ends with that, at a `/` or as a
  whole (`seg/hair_202407_per15/badger/abd_005.Tif`). Folder and file names are compared as they are, spaces and
  apostrophes included (`Pallas's cat/…`), case-sensitive. Two members for one path raise, and so do members
  that lie under different folders of the tar.
- **The masks.** 8 or 16 bit grey PNGs, read as stored: a pixel's value is the `PixelLabelID` of its class, and
  0 is a pixel on which nothing was drawn. The snippet does not rename or renumber ids. The class names are in
  the error that `array` left out raises (below), and belong in the binding's reasons.
- **The images.** TIFF files of one grey page of integers (MINISBLACK), read as stored. Of uncompressed strips
  only the rows asked for are read; a compressed strip or tile that the region meets is decoded whole.
- **Sizes.** An array holds the pairs of one size. Where the masks are of several sizes (here 1024 x 1280 and
  2048 x 2560, mixed within folders), `size` chooses: both arrays take the pairs whose **mask** has that height
  and width, so the two choices cannot differ, and the image array checks at open that each of its images has
  that size as well. Nothing is padded or resampled.

## urls

Exactly one: the tar's plain URL. The members are named by the `groundTruth` object, not by `<url>::<glob>`
(`io` reads `::` as a zip member).

## params and how each is chosen

No param needs `harness describe`: each is chosen from an error of this snippet, shown by `harness smoke`.

1. **`ground_truth`**: the full name in the tar of the MAT-file with the `groundTruth` object, e.g.
   `seg/gTruth_20241112.mat`. Bind the tar with no params: open fails and lists the `.mat` files among the
   tar's first 32 files with their sizes, and the folders passed, each with its number of files and the byte of
   its first header. Here it lists eleven: `seg/gTruth_20241112.mat` (13587 bytes), and the trained networks
   (61 to 117 MB) and `trainedInfo` files of the deposit's models. A `.mat` that holds no `groundTruth` object
   raises and lists its variables. The file is looked for among the tar's first 32 files only, from
   the tar's first byte whatever `start` says; a file over 64 MiB is refused.
2. **`array`**: `image` or `label`. With `ground_truth` alone, open fails and states what the object holds:
   its number of images and of masks, its label definitions as `'<name>' = <id>` (here
   `'hair' = 1, 'background' = 2, 'scale_bar' = 3, 'length' = 4`), and four of its mask and image paths. The
   label entry's `label_key` and the meaning of each id come from there.
3. **`size`**: `[height, width]`. With `array` and no `size`, open fails when the masks are of more than one
   size and lists each, e.g. `[1024, 1280] (980 pairs, e.g. 'seg/PixelLabelData_1/Label_1.png' with its image
   'hair_202407_per15/badger/abd_005.Tif'); [2048, 2560] (164 pairs, …)`. Bind one raw and one label entry per
   size. Where all masks are of one size, leave it out.
4. **`start`**: the byte of the tar header at which the walk for the masks and images begins (a multiple of
   512; default 0, the tar's first byte). It saves the files before it: here the masks begin at byte
   462524928, behind 460 MB of trained networks, and the images follow them at byte 471010304. The folder
   listing of step 1 gives the byte where it reaches the folder (`'seg/PixelLabelData_1/' (… files, first header
   at byte 462524928)`); a failed walk lists the folders it passed in the same way. Give every array the byte
   of whichever of the two folders lies first: an image array needs the masks as well (for the sizes), and a
   file before `start` is not found. A byte that is no tar header raises.

## What open and read cost

A tar has no index, so the files are found by walking its 512-byte headers, each of which states the name and
size of the file behind it (pax and GNU long-name headers included).

- The MAT-file: one request when it lies in the tar's first MiB, as it does here.
- The walk from `start` goes on until every file the array needs has been passed and stops there: the masks
  for a label array (here 1144 PNGs in 8.5 MB: three requests), the masks and all the images for an image
  array (here to the last image, about 2.2 GB behind `start`). It never walks from the tar's first byte to its
  end unless files are missing, which is then the error.
- `io` fetches whole 1 MiB blocks and puts at most 8 MiB in one request, four requests at a time. Where the
  next header is less than 8 MiB behind what the walk holds, the walk reads on without a gap: 8 MiB in one
  request, then 32 MiB as four requests at once. A file further on than that is hopped to, one request for its
  header's block. On a host that limits requests (Zenodo answered two of three with 429 while this was written),
  reading on is the cheaper walk for images of 1.3 and 5.3 MB: 263 answered requests for the example binding
  (2.19 GB, 23.5 minutes with 1203 refusals waited out), where a hop per image would be 1144. It costs the bytes, and they are not lost: every image the walk passed is in the
  job's block cache, so `read` of any plane costs no further request, and the second image array of a binding
  (the other size) walks through the cache.
- At open the image array also reads the TIFF directory of each of its images, and both arrays the 33-byte
  PNG header of each mask, all from the cache the walk filled. No pixel is read at open.
- `read` of an image plane takes the rows asked for; of a mask plane, the whole PNG (4 to 13 KB), which is one
  deflate stream. `access` is `plane`.

The tar is fetched whole only where the server has no Range (`NeedsFetch`).

## Known limits

- **One tar holds everything**: the MAT-file, the masks and the images. A session whose images lie in another
  archive needs another snippet.
- **v5 MAT-files only**, with one `groundTruth` variable saved as the struct its `saveobj` returns, and
  `LabelDefinitions` and `LabelData` in it as struct arrays (as R2024b writes them). A v7.3 file (HDF5), an
  object whose label data is a MATLAB table object, a `groundTruth` over a video or a custom reader, and a
  `groundTruthMultisignal` raise and say what was found.
- **Pixel labels only.** Rectangle, line, polygon and scene labels of the object are not read.
- **The MAT-file must be among the tar's first 32 files.**
- **The paths must share their folder layout with the tar**: a tar packed from another folder structure than
  the one the object recorded (renamed folders) finds nothing, and the error then lists the tar's folders and
  some of the object's paths.
- **Grey images only**: an RGB or multi-page TIFF raises. Masks stored as indexed or RGB PNGs raise.
- **No voxel size.** `voxel_size_nm` is `None`. The TIFF resolution tags of these files say 254 dpi, a print
  size. The pixel size of an SEM image depends on its magnification, which differs from image to image here;
  the images carry it as a drawn scale bar (class `scale_bar` of the masks).
- **A missing or misplaced file is found only by walking to the tar's end**, since only the end shows that a
  name is not there.
- An image whose mask has another size than the image raises at open of the image array for that size; such a
  pair cannot be bound.

## Example

`examples/zenodo-17063876-mammal-hair-scale-sem.yaml`: `seg.tar` of Zenodo record 17063876, two raw arrays and
two label arrays, one of each per size (980 pairs of 1024 x 1280, 164 pairs of 2048 x 2560).
