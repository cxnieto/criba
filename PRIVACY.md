# Privacy

Criba runs on your computer. It has no server, no account and no statistics, and it never checks for updates by itself.

- **What it reads**: names, sizes, dates and the content of the files in the places you add. Files that are only in the cloud are not downloaded unless you ask.
- **What it keeps**, in its own folder (`%LOCALAPPDATA%\Criba` on Windows, `~/.local/share/criba` elsewhere):
  - `memory.db`: fingerprints of files and, for documents, numbers made from their words. The text itself is not kept.
  - `removed.jsonl`: what you removed, with its path, so that it can be put back.
  - `places.json` and `quiet.json`: your places and the groups you hid.
  - `rclone.conf`: the permission of each account you connected. Whoever has this file can enter those accounts, so do not share it.
- **What leaves the computer**: requests to the clouds you connect, made by rclone, and the download of rclone from GitHub the first time.
- **To erase everything**: remove each account in the app, and then delete that folder. The permission can also be withdrawn on the page of each service.

Using it with the accounts of other people needs their yes: each one signs in to their own account.
