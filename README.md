# Criba

Finds repeated files, nearly equal photos and junk across your folders, Google Drive, OneDrive and the accounts of your family. You mark, it moves to the trash. *Criba* is Spanish for sieve.

![Criba showing what can go, with a repeated folder marked](docs/folders.png)

## What it finds

- **Copies** of the same file, also between different clouds. One copy always stays.
- **Whole repeated folders**, so you do not go through them file by file.
- **Versions of a document**, by what they say: Word, PDF, Excel, PowerPoint (also from before 2007), OpenDocument and plain text, even with another name, folder or format. It tells which ones are fully inside the newest and which have text of their own, and shows what changed, with money, dates, percentages and deadlines pointed out.
- **Similar photos**: the same one in another size, or several taken in a row. The best goes first. Edited ones, other shots and photos with their own video or negative are pointed out. Blurry ones apart. HEIC works.
- **The same video** in another size or format, such as the one that came back through WhatsApp.
- **The same inside**: a song or a video with other labels or cover, and `.zip` files with the same contents.
- **Files that do not open**: cut, half saved or empty inside, and whether there is a healthy one with the same name.
- **What programs make again**: Unity's `Library`, `node_modules`, virtual environments, Rust's `target`.
- **What takes the space**: a map where each box is as big as what it weighs, with what is left over in red. Go inside any folder.
- Leftovers of downloads, `.zip` files that are already unpacked, old installers, empty folders, and large files nobody touched in a year.

![The map of a folder, with what is left over in red](docs/space.png)

## Run it

```sh
uv tool install "criba[deep] @ git+https://github.com/cxnieto/criba"
criba
```

It opens a page that only your computer can use. Nothing is sent anywhere. Without `[deep]` it is 100 MB lighter, and does not look at videos, closed eyes or files with a password.

## The clouds

| | How |
| --- | --- |
| OneDrive, Google Drive or Dropbox already synced on this PC | Criba finds the folder. Nothing to set up |
| Another account of OneDrive or Dropbox | Sign in on the page of the service |
| Another account of Google Drive | Needs your own free Google key, about 5 minutes. The app explains the steps |

Accounts go through [rclone](https://rclone.org), which Criba downloads and checks. Each person signs in to their own account, and Criba never sees a password. Its access keys stay in your user folder.

## How it avoids deleting something you need

1. Nothing comes marked. The button that marks many at once skips whatever would lose something: a document with text of its own, an edited photo, another shot.
2. It refuses to take the last copy of anything.
3. Just before moving a copy, it compares the content again with the one that stays. If either changed, nothing moves.
4. Everything goes to the trash. Places without one (USB sticks, network folders, services that delete for good) are only read.
5. Folders of code are left alone: files repeat there on purpose.
6. If the same cloud is added twice, as a folder and as an account, it counts once. Otherwise "the copy" would be the original.
7. Files that belong to someone else are never taken.
8. Files that are only in the cloud are not downloaded unless you ask.

9. Undo puts files back from the trash of this computer. For a cloud account, its own page does it.
10. A place can be set to *look only*: it is compared, and it never loses a file.

Every move is written in `removed.jsonl`, in Criba's folder.

## How it knows

**Copies.** Files of different size are different, so only equal sizes are read whole. Each cloud publishes its own kind of fingerprint (MD5 and SHA-256, QuickXorHash, Dropbox's hash), so Criba computes for local files the ones that your clouds use. When they share none, it says "same name and size" and reads both before deleting. Which copy stays depends on where each one is, because their content is the same, and the page says why.

**Everything else is opened once**, in separate processes, so a file that hangs or breaks a decoder is skipped and the review goes on. Documents become a set of numbers, one for every five words in a row, and two documents share as many numbers as text. Photos are compared with a 128-bit gradient hash, a 16×16 thumbnail and their color. Songs and videos are compared by their sound and image data, without labels. The newest document is told by the date written inside it, because copying a file changes the other one.

**A closer look, when you ask for it.** It goes on while you use the results. Videos that last the same are compared at twelve moments. In a burst, it looks for the shot where nobody closes their eyes: a small network finds the faces and another one draws the eyelids. It never knows who anybody is, and keeps nothing of a face but how open its eyes are. A password that you type is used once and not saved, and neither is what it opened.

## How long it takes

11,000 generated files, 4 GB, with 700 photos of 12 megapixels and 2,150 documents, on a cloud machine with 2 cores:

| | First time | Second time |
| --- | ---: | ---: |
| Version 1.1 | 34 s | 5 s |
| Version 1.2 | 17 s | 5 s |

Version 1.2 only computes the fingerprints that your clouds use, opens small files in batches, and works on as many files at once as the computer has processors, less one. On a disk that spins, two. From one processor to two, the review went from 28 to 17 s; I have not measured it with more. The clouds go at the speed of the connection.

If the computer goes off in the middle, *Continue* goes on from the last three seconds. *See what there is so far* shows the results without waiting for the rest.

In another folder of 22,200 files it found the 200 edited copies and no others.

## Limits

- Google Photos cannot be read: Google does not let other programs see the library.
- Google Docs, Sheets and Slides are skipped, because they have no size or fingerprint.
- Files that are only in the cloud are compared by fingerprint and name until you choose to open them.
- Scanned pages are compared by how they look, unless `legible`, a reader of scans, is installed next to it.
- It does not open `.zip` files with a password.
- A video that was cut, or that has other borders, is another video for it.
- Closed eyes are a hint, never a reason to mark a photo. I measured it with 200 pictures of eyes, half of them closed, placed on one portrait, and it told all of them apart. They were of few people, all facing the camera: glasses, profiles and small faces are not measured.
- Emptying the trash is up to you. Until then, the space is still in use.
- Tested with folders and with rclone over local folders. Not yet with real accounts, so signing in again when a permission runs out is also untested there.

## Help and privacy

*Report a problem*, on the first page, makes a report without names of files, folders or people. Nothing is sent by itself. See [SUPPORT.md](SUPPORT.md) and [PRIVACY.md](PRIVACY.md).

## Tests

`uv run pytest` and `uv run python tests/e2e.py`, which uses the page in Chrome, checks what ends up in the trash and brings it back.

The faces use [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) (MIT) and the face mesh of [MediaPipe](https://github.com/google-ai-edge/mediapipe) (Apache 2.0), converted to ONNX. See [NOTICE](NOTICE).

MIT License.
