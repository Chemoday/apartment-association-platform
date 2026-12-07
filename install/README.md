# Installing the platform on your own server

This directory installs the Apartment Association Platform for one association on its own
virtual server (VPS). One command, about 15 minutes, no files to edit. The design behind it is
docs/epics/E13_ROLLOUT.md; the technical contract is docs/DEPLOYMENT.md, "The simple install".

## What you need

- A fresh VPS with **Ubuntu 22.04 or 24.04, or Debian 12**, on **x86_64 (amd64)**: 2 GB of memory
  and 20 GB of disk are enough for one building. ARM servers are not supported yet.
- `root` access over SSH.
- Docker: none (the installer installs it from Docker's own repository), or Docker Engine 25 or
  newer with Docker Compose 2.20.2 or newer. Older versions, such as the `docker.io` package of
  Debian 12, are refused with a message: update Docker first.
- Ports **80 and 443** free on the server (the installer stops if another program uses them).
- Optional: an own address such as `kyhistu.example.ee`. Without one, the site gets an address
  of the form `203-0-113-7.sslip.io`, which works at once.
- Optional: a mailbox that can send mail over SMTP (an app password of a regular mailbox is fine).
  Without it the platform works, but residents cannot be invited by e-mail until it is set.

## Install

As `root` on the server:

```sh
curl -fsSLO https://github.com/Chemoday/apartment-association-platform/releases/latest/download/install.sh
bash install.sh
```

This installs the latest version of the platform. For a given version on a new server, download the
installer of that release instead: `.../releases/download/v0.2.0/install.sh` (the releases and their
notes are on the project's GitHub page, under Releases). On a server that runs the platform
already, an installer only changes the answers and keeps the installed version; `update.sh`
(below) changes the version.

The installer first prepares the server without asking anything (2 to 3 minutes: it checks the
server, installs Docker when it is missing and downloads the platform). Then it asks at most five
questions, and after them it finishes on its own:

1. **The address of the site.** Type an own hostname, only the name: `kyhistu.example.ee` or
   `example.ee`, without `https://`, a port or a path. Before that, point it at the server: one DNS
   record of type `A` with the server's public IP, which the installer shows. The installer checks
   the record and tells you what to fix. Press Enter for no own address: the site then gets
   `<ip-with-dashes>.sslip.io`.
2. **Demo or a real installation.** A demo fills in a fictitious building that anyone can look at
   and act in as any role; it sends no mail. Questions 3 to 5 are skipped. A demo cannot later
   become the real installation: install the real one on a fresh server, or start over (below).
3. **The building.** Its address is looked up in the public building register of Estonia; pick
   the right building from the list, or type the address by hand when the register is not
   reachable or does not find it. Then the name of the association (for example `KÜ Näide 5`) and,
   optionally, its registry code (8 digits in Estonia).
4. **The chairman's e-mail.** The chairman gets an invitation to the site.
5. **E-mail (SMTP)**: the server, port, user name, password and the sender address of the mailbox
   the site sends from. The password is not shown while you type. Press Enter at the first prompt
   to skip it.

At the end the installer prints the address of the site, **the chairman's invitation link (shown
once; it is not written to any file)** and the next steps. With SMTP set, the chairman also gets
the invitation by e-mail.

## Afterwards

- **The apartments and meters: the chairman sets them up in the app.** After signing in on a
  computer, the chairman's dashboard offers "Set up your building": apartments from the register,
  by count or from the chairman's own spreadsheet, the entrances, parking spaces and garages, and
  the meters, checked as they are typed and written at once (docs/API.md section 1, "Setting up
  the building in the app"). Nothing to do on the server.

  **For administrators, the same from the command line.** When the register found the building,
  the installer wrote `/opt/aap/site/building-template.csv` with its apartments (numbers, areas,
  floors). It holds no personal data.
  1. Copy it to the computer of whoever fills it in (usually the chairman), for example
     `scp root@<server>:/opt/aap/site/building-template.csv .`
  2. Open it in a spreadsheet. LibreOffice asks how to read it: tick only "Semicolon" (with
     "Comma" too, the areas split in two). Fill in the entrances (they are empty: the import
     waits until every apartment has one) and the meters: cold and hot water are prefilled; delete the rows of
     meters an apartment does not have; the reading of the last bill goes into `initial_value`
     where you have it (else the resident's first reading starts the meter); type serial numbers
     into a column formatted as text. A shop or an office the register left out can be added as a
     row like an apartment.
  3. Save it as "CSV UTF-8" and copy it back (`scp building-template.csv
     root@<server>:/opt/aap/site/`).
  4. Check it: `docker exec -i aap-site-backend-1 python -m src.app.filling import-building
     --file - --dry-run < /opt/aap/site/building-template.csv`. Every problem names its row and
     column. Then the same without `--dry-run` imports it.

  Without a register match, write a template for N apartments into a new file first (never over
  one you filled in): `docker exec aap-site-backend-1 python -m src.app.filling
  building-template --out - --apartments N > /opt/aap/site/building-template-new.csv`. The rules
  of every column are in docs/API.md section 1 ("Filling the building of a new installation"). A
  building is filled once; changing it later is a planned feature.
- **If the chairman is gone** (died, left, or lost their mailbox) and nobody can manage the people
  in the app: invite a new chairman, the person the general meeting chose, from the server:
  `docker exec -i aap-site-backend-1 python -m src.modules.auth create-chairman --email -
  --force --print-link`, then type their e-mail address and press Enter (read from the input, it
  stays out of the shell history). The new chairman signs in and lowers or closes the old chairman's
  account in the app; if the old chairman also had owner access to an object, that access is ended
  first with a second board member's confirmation (or after 14 days in a board of one). Without
  `--force` the command refuses while the building has an active chairman.
- **Checking the e-mail settings:** `docker exec aap-site-backend-1 python -m src.modules.auth
  test-mail` sends one test e-mail to the chairman (to nobody else). Exit code 0: it went out;
  1: no active chairman with an e-mail address; 3: the mail server refused it or does not
  answer; 4: e-mail is not set up (all codes: docs/CONTRACT.md section 5).
- **Statistics:** `docker exec aap-site-backend-1 python -m src.app.stats` shows the size of the
  database and the files, the e-mails sent and failed, the characters of translation, and how
  many accounts and actions of each kind there are this month and the last (counts only, never
  who; add `--json` for a script: docs/API.md section 17).
- **Backups** (docs/DEPLOYMENT.md "Backups"): the installer sets up the backup script and its
  timers, but they run only once you tell them where to store the copies. Create an S3-compatible
  bucket at a provider other than your server's (for example Backblaze B2, Cloudflare R2 or
  Google Cloud Storage) and a key for it, then write `/opt/aap/site/backup.env` (as root, mode
  600, keep a copy of it in your password manager: without the password the backups cannot be
  read):

  ```
  RESTIC_REPOSITORY=s3:https://<endpoint>/<bucket>/<a name for this site>
  RESTIC_PASSWORD=<a long random password>
  AWS_ACCESS_KEY_ID=<the key>
  AWS_SECRET_ACCESS_KEY=<its secret>
  ```

  Then run the installer again: it turns the backups on. From then on the database, the files and the secrets are copied
  every 6 hours and checked every day; `bash /opt/aap/bin/aap-backup site status` shows the newest
  copy, and `bash /opt/aap/bin/aap-backup site restore` brings it back on a new server after you
  ran the installer there.
- **Run the installer again** at any time: it shows your previous answers as defaults (press Enter
  to keep them) and keeps every secret and all data. This is how you set or change the e-mail
  settings later. It never invites a chairman again unless you ask for it.
- **Update** to the latest version: `bash /opt/aap/bin/update.sh`, or to a given one:
  `bash /opt/aap/bin/update.sh v0.3.0`. Read the notes of the release first. A failed update rolls
  back on its own. Going back to an older version is refused: the database of a newer version may
  not work with an older one (`--allow-downgrade` exists for the rare case when the release notes
  say it is safe).
- **Which version runs:** the last line of `/opt/aap/install.log` that says `deploy ok`, or
  `cat /opt/aap/releases/$(cat /opt/aap/site/current_sha)/VERSION`.
- **Where things are:** everything lives in `/opt/aap`. `/opt/aap/install.log` records what the
  installer and the updates did; it holds no passwords, no e-mail addresses and no links. After a
  move from a backup, `/opt/aap/restore.log` (readable by root only) holds the restore's output.
- **Start over** (deletes all data of the site): `bash /opt/aap/bin/uninstall.sh --delete-data`.

## Without questions

Every answer can be given on the command line, which is how the installer is tested:

```sh
bash install.sh --yes --host kyhistu.example.ee --mode real \
    --building-address "Näide tn 5, Tallinn" --association-name "KÜ Näide 5" \
    --registry-code 80123456 --chairman-email chair@example.ee \
    --smtp-host smtp.example.ee --smtp-port 587 --smtp-user site@example.ee \
    --smtp-from site@example.ee --smtp-password-file /root/smtp-password
```

`bash install.sh --help` lists every option. The SMTP password is read from a file (or typed),
never taken from the command line, so it never lands in the shell history.

## Moving to this server: from a backup or from a hosting

A fresh server can take over an existing association, with all its data, in one command: after a
server was lost (from your own backup), or when you leave a hosting (from the export the hosting
hands you: a folder and its password). Put the backup's settings in a file only root can read
(`chmod 600`). For an export, the folder and its password:

```
RESTIC_REPOSITORY=/root/export
RESTIC_PASSWORD=<the password>
```

For your own backups, the four lines of your `backup.env` (above): the `s3:https://...` address,
its password and the two lines of the storage key.

then, on the new server:

```sh
bash install.sh --restore --backup-env /root/backup.env
```

It checks the backup before it installs anything, then asks for the site's name and the e-mail
settings, like an install, and nothing about the building or the chairman: they come from the
backup. Everyone signs in as before. Point the site's name at the new server afterwards. The
version installed is never older than the backup (give a newer one with `--version` if asked).
`--backup-run <run>` takes another run than the newest. The file with the password is copied
for the run only; delete it afterwards and set up your own backups (above). Exit codes and the
details: docs/CONTRACT.md section 7.
