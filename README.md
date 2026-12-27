# Criba

Finds repeated files, nearly equal photos and junk across your folders, Google Drive, OneDrive and the accounts of your family. You mark, it moves to the trash. *Criba* is Spanish for sieve.

![Criba showing what can go, with a repeated folder marked](docs/folders.png)

## What it finds

- **Copies** of the same file, also between different clouds. One copy always stays.
- **Whole repeated folders**, so you do not go through them file by file.
- **Versions of a document**, by what they say: Word, PDF, Excel, PowerPoint, OpenDocument and plain text, even with another name, folder or format. It tells which ones are fully inside the newest and which have text of their own, and shows the difference.
- **Similar photos**: the same one in another size, or several taken in a row. The best goes first. Edited ones, other shots and photos with their own video or negative are pointed out. Blurry ones apart. HEIC works.
- **The same inside**: a song or a video with other labels or cover, and `.zip` files with the same contents.
- **Files that do not open**: cut, half saved or empty inside, and whether there is a healthy one with the same name.
- **What programs make again**: Unity's `Library`, `node_modules`, virtual environments, Rust's `target`.
- Leftovers of downloads, `.zip` files that are already unpacked, old installers, empty folders, and large files nobody touched in a year.

## Run it

```sh
uv tool install https://github.com/cxnieto/criba
criba
```

It opens a page that only your computer can use. Nothing is sent anywhere.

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

**Copies.** Files of different size are different, so only equal sizes are read whole. Each cloud publishes its own kind of fingerprint (MD5 and SHA-256, QuickXorHash, Dropbox's hash), so Criba computes all of them for local files and uses whichever two places share. When they share none, it says "same name and size" and reads both before deleting. Which copy stays depends on where each one is, because their content is the same, and the page says why.

**Everything else is opened once**, in separate processes, so a file that hangs or breaks a decoder is skipped and the review goes on. Documents become a set of numbers, one for every five words in a row, and two documents share as many numbers as text. Photos are compared with a 128-bit gradient hash, a 16×16 thumbnail and their color. Songs and videos are compared by their sound and image data, without labels. The newest document is told by the date written inside it, because copying a file changes the other one.

On a cloud machine with 2 cores, 22,200 generated files, 2,200 of them Word documents, took 29 s the first time and 14 s the second, because it remembers what it read. It found the 200 edited copies and no others.

## Limits

- Google Photos cannot be read: Google does not let other programs see the library.
- Google Docs, Sheets and Slides are skipped, because they have no size or fingerprint.
- Files that are only in the cloud are compared by fingerprint and name until you choose to open them.
- It does not read `.doc`, `.xls`, `.ppt`, files with a password, or the text of scanned pages. Of those it says so. It does not recognize the same video in another quality.
- It cannot tell which shot of a burst is the good one: closed eyes are for you to see.
- Emptying the trash is up to you. Until then, the space is still in use.
- Tested with folders and with rclone over local folders. Not yet with real accounts, so signing in again when a permission runs out is also untested there.

## Help and privacy

*Report a problem*, on the first page, makes a report without names of files, folders or people. Nothing is sent by itself. See [SUPPORT.md](SUPPORT.md) and [PRIVACY.md](PRIVACY.md).

## Tests

`uv run pytest` and `uv run python tests/e2e.py`, which uses the page in Chrome, checks what ends up in the trash and brings it back.

MIT License.
