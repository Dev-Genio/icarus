# Icarus Mac mini handoff

The Mac mini collects headlines and public reactions, keeps its working state in SQLite, and publishes a snapshot to Neon roughly once a minute. Vercel continues to serve the public site and the private stats dashboard. The Mac mini listens on `127.0.0.1:8000` for local checks. No inbound port or public IP is required.

The ZIP has app source, built dashboard assets, service scripts, and an encrypted payload. The payload includes the current SQLite data, the OpenAI key, the Neon publisher connection, and the Icarus stats password from the source configuration. Vercel's separate hosted database and signup variables stay in Vercel. Keep the unlock key separate from the ZIP while transferring or storing them. The installer uses the key without printing any credentials.

## 1. Stage the service

Use an administrator account on the Mac mini. Install Python 3.11–3.14 if needed. With Homebrew, one option is `brew install python@3.13`. No Node, LM Studio, Playwright, or Whisper installation is needed for this setup. Python downloads the small collector dependencies at install time.

Extract the ZIP, save the unlock key in a separate local location, then open Terminal in the extracted `Icarus-Mac-mini` folder:

```sh
chmod 600 /path/to/icarus-unlock-key.txt
bash ./install.sh /path/to/icarus-unlock-key.txt
```

If macOS picks an older Python, select the installed one explicitly:

```sh
ICARUS_PYTHON="$(brew --prefix python@3.13)/bin/python3.13" \
  bash ./install.sh /path/to/icarus-unlock-key.txt
```

The installer verifies the payload and SQLite snapshot, builds a fresh virtual environment, and stages the app in `/Library/Application Support/Icarus`. It sets owner-only permissions on `.env` and writes the service definition. Staging leaves the collector stopped.

## 2. Switch the publisher

**Keep only one publisher for this Neon database.** The publisher replaces the hosted snapshot transactionally. Starting an older or empty separate collector can overwrite the hosted view with stale data.

1. Stop the collector on the old Mac. If it is running in a terminal, press Ctrl-C there. If detached, check the PID with `lsof -nP -iTCP:8000 -sTCP:LISTEN`, confirm it is Icarus, send `kill -INT <PID>`, and wait for the process to exit.
2. If the old collector kept syncing after this ZIP was created, refresh the staged SQLite snapshot before activating the service. Follow the optional fresh snapshot procedure below.
3. Register and start the daemon on the Mac mini.

```sh
sudo install -m 644 -o root -g wheel \
  "/Library/Application Support/Icarus/collector.plist" \
  /Library/LaunchDaemons/com.dev-genio.icarus.plist
sudo launchctl enable system/com.dev-genio.icarus
sudo launchctl bootstrap system /Library/LaunchDaemons/com.dev-genio.icarus.plist
```

Check the service and local API:

```sh
sudo launchctl print system/com.dev-genio.icarus
curl -fsS --max-time 15 'http://127.0.0.1:8000/api/stories?page_size=10' >/dev/null
tail -n 40 "/Library/Application Support/Icarus/logs/collector-error.log"
```

To confirm publication, check that the UTC `as_of` timestamp from the public API advances after the cutover. Run this twice a minute or two apart.

```sh
curl -fsS --max-time 30 'https://icarus.dev-genio.com/api/dashboard' |
  python3 -c 'import json,sys; print(json.load(sys.stdin).get("as_of"))'
```

### Refresh the snapshot before cutover

On the old Mac after its collector stops, extract a fresh copy of the handoff folder and run this from it:

```sh
bash ./refresh-private.sh "/path/to/Public Perception Intelligence" /path/to/icarus-unlock-key.txt
```

Transfer only the resulting `private.tar.gz.enc` and `private.tar.gz.hmac` to the matching handoff folder on the Mac mini. If you already staged the first snapshot, use the following before starting the Mac mini service. The current database is moved aside as a backup. The installer has already configured the credentials.

```sh
(
  set -eu
  umask 077
  key=/path/to/icarus-unlock-key.txt
  home="/Library/Application Support/Icarus"
  "$home/.venv/bin/python" ./verify-payload.py private.tar.gz.enc "$key" private.tar.gz.hmac
  tmp="$(mktemp -d)"
  trap 'rm -rf -- "$tmp"' EXIT
  /usr/bin/openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -md sha256 \
    -in private.tar.gz.enc -pass "file:$key" |
    /usr/bin/tar -xzf - -C "$tmp" live.sqlite3
  test -s "$tmp/live.sqlite3"
  mv "$home/data/live.sqlite3" "$home/data/live.sqlite3.pre-cutover.$(date +%Y%m%d%H%M%S)"
  install -m 600 "$tmp/live.sqlite3" "$home/data/live.sqlite3"
)
```

## 3. Power and internet recovery

- In **System Settings → Energy**, turn on **Prevent automatic sleeping when the display is off**. Let the display sleep normally. Choose **Start up when power is connected → Always** if available, or turn on **Start up automatically after a power failure**. The labels depend on the Mac model and macOS version. [Apple Energy settings](https://support.apple.com/guide/mac-help/-mchlp1168/mac)
- The system LaunchDaemon starts once macOS boots and supervises the collector without requiring a desktop session. FileVault can require an unlock after a cold boot. Apple silicon on macOS 26 or later can support unlocking over SSH when Remote Login is configured and the Mac has network access. Test the exact power-return path on the Mac mini before relying on unattended recovery. [Apple FileVault startup guidance](https://support.apple.com/guide/security-pdf/managing-filevault-sec8447f5049/web)
- When the internet drops, source polls keep retrying and the local SQLite data stays on disk. Neon keeps the last committed snapshot. The publisher retries roughly once a minute after a failed attempt and resumes when the connection comes back. The app cannot recover items that upstream sources stop serving during the outage.
- To validate recovery, disconnect networking briefly, reconnect it, and check that the public `as_of` timestamp advances again. Test a normal restart first, then test power return during a maintenance window. Ethernet helps the machine reconnect without relying on a logged-in Wi-Fi session.

## Routine operations

| Task | Command |
| --- | --- |
| Restart the collector | `sudo launchctl kickstart -k system/com.dev-genio.icarus` |
| Stop until manually reloaded | `sudo launchctl bootout system/com.dev-genio.icarus` |
| Start after a stop | `sudo launchctl bootstrap system /Library/LaunchDaemons/com.dev-genio.icarus.plist` |
| Follow collector logs | `tail -F "/Library/Application Support/Icarus/logs/collector-error.log"` |
| Check power settings | `pmset -g custom` |
| Check FileVault | `fdesetup status` |

Before permanently retiring the old Mac, verify that the new publisher is healthy. To roll back a failed cutover, stop the Mac mini daemon before starting the old collector. If the Mac mini has since collected newer data, transfer its SQLite snapshot back first.

Edit the installed `.env` using the account that ran the installer and restart the service to apply changes. The Decisions budget defaults to **5 requests per UTC hour, 60 per UTC day**, with up to **12 per day** for news enrichment. Set `PPI_DECISIONS_DAILY_CALLS=0` to pause paid calls. The SQLite snapshot transfers the existing request counters along with the collection history.

For a code update, stop the service, back up its SQLite database and `.env`, replace the application files from a new bundle, update the virtual environment dependencies as needed, then bootstrap the service again. Keep the installed `.env`, `data`, and `logs` directories. Rotate the two log files during a maintenance window by stopping the daemon, moving them to archival names, and starting it again.
