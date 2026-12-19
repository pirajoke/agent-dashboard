# Agent Dashboard

Static publishing surface and Python builder for an agent-orchestration command center. It combines project state, runtime health, usage, communications, and local service controls into one browser dashboard.

The public repository contains the builder, a generated static snapshot, and privacy-focused tests. Live owner actions require an explicitly configured loopback service and are not available from the public GitHub Pages view.

## Agent operating contract

[AGENTS.md](AGENTS.md) is the shared project contract for Claude, Codex, and
other agents. It defines the visual portfolio model, resumable multi-hour work,
coordination, truthful status, privacy, and verification. [CLAUDE.md](CLAUDE.md)
imports that contract and retains the runtime reference. The product requirements
in these documents are not evidence that a background executor or feature is live.

## Repository map

| Path | Purpose |
|---|---|
| `builder/dashboard_builder/` | Modular Python dashboard builder |
| `builder/dashboard-assets/` | Shared CSS, JavaScript, and visual assets |
| `builder/dashboard-server-m4.py` | Local owner API with authentication and privacy filtering |
| `builder/tests/` | Builder, authentication, and privacy regression tests |
| `index.html` | Published static dashboard snapshot |
| `live-feed.json` | Sanitized generated feed used by the static view |
| `docs/` | Architecture and product-review notes |

## Local validation

The builder uses only the Python standard library. Run its deterministic checks from the repository root:

```bash
PYTHONPATH=builder python3 -m unittest discover -s builder/tests -v
python3 -m compileall -q builder
python3 -m json.tool live-feed.json >/dev/null
```

## Release check

After a merge, check the release on the Mac mini with one read-only command instead of asking the owner to look:

```bash
python3 builder/verify_release.py --expect <text the change adds>
```

It confirms that auto-deploy put `origin/main` (or `--sha`) live without a failure or rollback, that `:7777` answers 200 and serves every `--expect` text, runs the full test suite on that commit in a throwaway worktree, and takes desktop (1440×1000) and phone (390×844) screenshots through headless Chrome, failing on sideways scroll or uncaught page errors. The report and screenshots go to `~/.agent-bridge/release-checks/<time>/`. Exit code 0 means all good, 2 means auto-deploy has not picked the commit up yet (rerun in 5 minutes), 1 means a failure.

Without access to the Mac mini (a cloud agent, for example), read the GitHub commit status `mac-mini/deploy` on the merged commit. Auto-deploy sets it through the Mac mini's signed-in `gh`: `success` when the commit is live, `failure` after a failed deploy or health check and its rollback.

```bash
gh api repos/pirajoke/agent-dashboard/commits/<sha>/statuses --jq '.[] | select(.context=="mac-mini/deploy") | [.state, .description] | @tsv'
```

## MacBook Pro: the same automatic updates

The MacBook Pro keeps its repo code current the same way: the collectors, and the Health API script `builder/macbook/macbook-pro-health.py` once it is in git. Install once, by hand, on the MacBook:

```bash
git clone https://github.com/pirajoke/agent-dashboard ~/agent-dashboard 2>/dev/null
cd ~/agent-dashboard && git pull --ff-only && builder/deploy_macbook.sh
```

This installs `com.pirajoke.macbook-auto-update`. Every 5 minutes it runs `auto_deploy.py` with `builder/deploy_macbook.sh`. That restarts the Health API only when its script changed, checks `:8880/api/all`, and rolls back if the check fails. It marks the commit `macbook-pro/deploy` on GitHub when `gh` is signed in there. A sleeping MacBook catches up when it wakes.

## Runtime model

The production builder runs on an owner-controlled Mac mini and reads approved local operational sources. It produces:

- a local interactive dashboard;
- a sanitized static snapshot for GitHub Pages;
- an Obsidian operations summary.

Source changes belong in `builder/`. Runtime deployment and publication are separate operator actions and are intentionally not performed by CI.

### Media studio

In the owner dashboard, open Медиа → Студия and choose a template or a blank brief.
Save three scenes, a target audience, an intended action and optionally an HTTPS reference and landing page.
A review note opens a revision task. Edit the scenes to close it and compare revisions.
You can also replace a single scene along with a note. Acceptance is local to the script.
A 15-second silent animated text preview is rendered in the browser. Download requires MediaRecorder
and an active tab. The browser chooses the recording format. No reference media is fetched.
Versioned UTM links and manual measurements are available under Результаты. Missing counts remain unknown.

Owner-only GET and POST /api/media/studio store drafts separately, alongside CONTENT_FACTORY_DB
with the suffix .studio.sqlite. Writes must match the latest revision. On a conflict, copy unsaved edits
before refreshing. There is no outbound publishing, paid generation, automatic rewriting or analytics sync.
Rolling back the dashboard leaves studio data intact.

### Art Euphoria publishing queues

On the Mac mini, the owner's `posting-schedule.json` beside the Content Factory database contains the Instagram `account`, an IANA `timezone`, and `week` (`mon` through `sun`, each with three or six distinct `time` and `source` entries). Keep this file private (`0600`). Accepted sources are `buffer`, `reference` and `telegram`. The owner can add a ready-to-publish carousel in Media → Instagram using its caption and ordered HTTPS JPEG links. The queue reserves the next free slot and shows the publisher's status.

The `com.pirajoke.media-schedule` service uses the same `MEDIA_INSTAGRAM_ACCESS_TOKEN` environment configuration as the direct publisher. The token must belong to the configured professional account and allow content publishing. When there is no provider access, the service makes no external publication calls. Disable the service or remove the private schedule from its active location to stop future sends while keeping the queue and receipts.

Art Euphoria on X uses its own private `posting-schedule-x.json` in the same directory, with account `arteuphoriaclub` and the same calendar schema. In Media → X, add an approved text and one to four ordered JPEG or PNG files of at most 1 MiB each. The scheduler uses `MEDIA_ART_X_ACCESS_TOKEN` from the worker environment and verifies the authorized username before uploading any images. The images are attached to a single post. To pause only X, move its schedule file out of the active location. Slots and idempotency keys are independent by platform.

The X queue defaults to a text limit of 280. The bundled [twitter-text port](builder/twitter_text/README.md) applies X's weighted counting rules locally. Set `max_text_length` to `25000` only after verifying that the Art account supports longer posts through the API. Completed jobs retain a digest for duplicate-request detection, releasing the uploaded image payload from the queue.

The owner schedule API also accepts a video draft. Send the usual `idempotency_key`, `title`, `caption` and optional `due_at` with these fields in place of `images`.

- `video` is one base64-encoded MP4 up to 16 MiB, with H.264 video at 23–60 fps and a duration of 3–60 seconds. Instagram requires 9:16 and a width up to 1920 pixels. The server requires `ffprobe` to validate the clip.
- `cover` is a base64-encoded JPEG up to 512 KiB. The existing queue card uses it for the owner preview.
- `thumbnailOffset` is an integer in milliseconds from the start of the clip. Buffer uses it to select the Instagram thumbnail frame.

Video drafts go through Buffer. They become an Instagram Reel shared to the feed or an X video post on the configured lane.

## Security boundary

- Never publish tokens, raw task content, private issue titles, chat messages, local file contents, or unsanitized health payloads.
- Public endpoints fail closed and expose only allowlisted aggregate fields.
- Owner-only task detail and write actions require the local bearer-token flow.
- Browser-side calls to the owner API stay on loopback; the static page must remain useful when that API is unavailable.
- Review generated `index.html` and `live-feed.json` before publishing them.

## License

MIT. See [`LICENSE`](LICENSE).
