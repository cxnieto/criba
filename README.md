# Criba

Finds repeated files, nearly equal photos and junk across your folders, Google Drive, OneDrive and the accounts of your family. You mark, it moves to the trash. *Criba* is Spanish for sieve.

![Criba showing what can go, with a repeated folder marked](docs/folders.png)

## What it finds

- **Copies** of the same file, also between different clouds. One copy always stays.
- **Whole repeated folders**, so you do not go through them file by file.
- **Similar photos**: the same one in another size, or several taken in a row. The best goes first. Blurry ones apart. HEIC works.
- **What programs make again**: Unity's `Library`, `node_modules`, virtual environments, Rust's `target`.
- Leftovers of downloads, `.zip` files that are already unpacked, old installers, empty folders, versions of the same work, and large files nobody touched in a year.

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

1. Nothing comes marked.
2. It refuses to take the last copy of anything.
3. Just before moving a copy, it compares the content again with the one that stays. If either changed, nothing moves.
4. Everything goes to the trash. Places without one (USB sticks, network folders, services that delete for good) are only read.
5. Folders of code are left alone: files repeat there on purpose.
6. If the same cloud is added twice, as a folder and as an account, it counts once. Otherwise "the copy" would be the original.
7. Files that belong to someone else are never taken.
8. Files that are only in the cloud are not downloaded unless you ask.

Every move is written in `removed.jsonl`, in Criba's folder.

## How it knows

Files of different size are different, so only equal sizes are read. Each cloud publishes its own kind of fingerprint (MD5 and SHA-256, QuickXorHash, Dropbox's hash), so Criba computes all of them for local files and uses whichever two places share. When they share none, it says "same name and size" and reads both before deleting. Photos are compared with a 128-bit gradient hash plus a 16×16 thumbnail.

On a cloud machine with 2 cores, 40,000 small files took 13 s the first time and 5 s the second, because it remembers fingerprints.

## Limits

- Google Photos cannot be read: Google does not let other programs see the library.
- Google Docs, Sheets and Slides are skipped, because they have no size or fingerprint.
- Similar photos are only looked for in files that are on this computer.
- Emptying the trash is up to you. Until then, the space is still in use.
- Tested with folders and with rclone over local folders. Not yet with real accounts.

## Tests

`uv run pytest` and `uv run python tests/e2e.py`, which uses the page in Chrome and checks what ends up in the trash.

MIT License.
