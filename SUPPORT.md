# When something goes wrong

| What you see | What it means | What to do |
| --- | --- | --- |
| The permission of the account ran out | Google ends it every 7 days while your key is in test mode. The others do it after months without use | *Sign in again*, next to the account |
| The service asks to go slower | It limits requests per minute. Criba already sends 8 per second at most and tries again | Wait some minutes |
| A place could not be read | It is left out of the comparison, because a half-read place would give wrong copies | Fix the cause and look again |
| Some folders did not let me in | Windows or the owner closed them | Run it as the user who owns them, or leave them |
| Not read, crash or slow | The decoder failed with that file. It was skipped and nothing about it is suggested | Report it |
| It says that Criba closed | It closes by itself 10 minutes after its page does | Open it again |

## Reporting a problem

Use *Report a problem* on the first page, copy the text and paste it in a [new issue](https://github.com/cxnieto/criba/issues/new). Do not attach your files or `rclone.conf`.

Security problems go to christianxnietog@gmail.com, not to a public issue.

This is a free project by one person, without a warranty or a promised answer time. Keep a backup of what you cannot lose.
