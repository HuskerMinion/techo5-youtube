# techo5-youtube

YouTube on an Echo Show running [TECHO5](https://github.com/HuskerMinion/techo5), by voice: say
"play nasa launch on youtube", tap one of six tiles, and it plays on the Show you spoke to.

Created by Stoney (stoney66), from his [techo5-yt-streamer](https://github.com/stoney66/techo5-yt-streamer);
this version by HuskerMinion.

> **Personal use only.** This fetches videos from YouTube with yt-dlp. YouTube's
> [Terms of Service](https://www.youtube.com/t/terms) apply to you when you use it; it is meant for
> your own household, on your own network. It is **not part of TECHO5** and not in TECHO5's signed
> add-on catalog: TECHO5 doesn't ship, review or support it.

```
"play nasa launch on youtube"
  -> Home Assistant: intent -> script.techo5_yt_show (the Show whose satellite is "processing")
  -> resolver /search?q=...  -> 6 results, tiles at /thumb/<search id>/<n>.jpg and /thumb/<a|b>/<n>.jpg
  -> the Show's drawn dashboard shows view a or b of the picker -> tap a tile
  -> script.techo5_yt_pick -> resolver /pick -> yt-dlp | ffmpeg -c copy -> MPEG-TS /stream
  -> esphome.<show>_play_video
```

The Show can't play YouTube's own addresses (Google answers 403), so a small container on your LAN
does the fetching: yt-dlp downloads the video and ffmpeg repackages it as MPEG-TS without
re-encoding it, so the container needs very little CPU.

## What's different from Stoney's original

- **Fresh tiles every time.** Each search gets its own id, and its tiles are served at
  `/thumb/<search id>/<n>.jpg` with `Cache-Control: no-store`. TECHO5's drawn dashboard keeps a
  picture by its address and refreshes it every 10 minutes, and a Home Assistant dashboard can't
  template a picture's address, so the picker dashboard has two views, `a` and `b`, which searches
  take turns at (`/thumb/a/<n>.jpg` is always the newest search in slot a). Each search changes the
  view the Show is on, so the Show drops the pictures it kept and fetches new ones, and an old tile
  can't stay up after a new search. A tap names its view, so it always plays the tile you see.
- **Six tiles** by default (two rows on a Show 5 without scrolling), each with its title drawn under
  the picture, its number, its age and its length. Set any count from 1 to 12.
- **The picker closes by itself.** If nothing is picked within 60 seconds, the tiles come down and the
  Show's own **Dashboard** and **Dashboard to show** settings are put back as they were, read from
  the Show rather than hard-coded. A **Close** button on the picker does the same at once.
- **Plays on the Show you spoke to**: the one whose assist satellite is `processing` (the voice
  request's device id has been unreliable for this), then the Show that searched last, then a
  default.
- **A Home Assistant package** instead of snippets to copy: rest commands, helpers, scripts, intent
  scripts and the voice sentences in a few files, filled in for your setup by `tools/configure.py`,
  which also writes the picker dashboard.
- **More voice commands**: "play channel <name>" (a channel's latest uploads as tiles), "next video",
  "pick number 3", "stop / pause / resume the video".
- **Channels**: by name (a YouTube channel search), by @handle or address, or by your own names for
  them in `config/channels.json`.
- **Better format choice**: the resolver reads the video's formats first and takes the tallest
  H.264 one up to 720p with audio the Show plays (AAC, Opus, MP3, AC-3); that is 360p (format 18) for
  most YouTube videos. `MERGE=1` (experimental) joins separate H.264 video and audio for real 720p.
- **Container**: a health check, yt-dlp updated on start and daily on a release channel you choose
  (stable, nightly or a pinned version) with each update logged, deno included, a non-root user,
  CPU and memory limits, and the port published on your LAN address only. The resolver itself
  answers only LAN (private and loopback) addresses unless told otherwise.
- **Kids mode**: only the channels you list can be searched and played ([Kids mode](#kids-mode)).
- **More results**: "more results" or the picker's **More** button brings the next six tiles.
- **Tests** for the resolver's pure parts and the configure tool, with no network needed.

## Requirements

- Docker with Compose, on a machine the Show and Home Assistant can both reach.
- Home Assistant 2024.10 or newer, with the TECHO5 Show added through ESPHome and its voice assistant
  set up.
- On the Show: **Video** switched on, and **Connect to Home Assistant** done on its setup page (the
  picker is a *drawn* dashboard, which needs the device's Home Assistant token).

## 1. Run the container

```sh
cp .env.example .env            # set LAN_IP to this machine's LAN address
docker compose up -d --build
docker compose logs -f          # "listening on 0.0.0.0:8099", then the yt-dlp update line
curl "http://192.168.x.y:8099/health"
curl "http://192.168.x.y:8099/search?q=nasa+launch"    # {"search_id": ..., "slot": "a", "results": [...]}
```

Keep the port on your LAN. It has no authentication: anyone who can reach it can make this machine
download and stream video. Don't port-forward it. `LAN_IP` in `.env` publishes it on that address
only, and it has to be set: the container won't start without it. Clients outside private
networks are refused; add a VPN's range with `ALLOW_NETS` (such as `100.64.0.0/10`).

Channel names of your own go in `config/channels.json` (copy `config/channels.example.json`):

```json
{ "space": "https://www.youtube.com/@NASA" }
```

## 2. Home Assistant

Fill the files in for your setup. `--node` is the Show used when no Show was spoken to, by its
ESPHome name as its actions have it (`esphome.kitchen_show_play_video` is `kitchen_show`):

```sh
python3 tools/configure.py --resolver http://192.168.x.y:8099 --node kitchen_show
```

That writes into `build/`. Copy them into Home Assistant's config folder:

| From `build/` | To `<config>/` |
|---|---|
| `packages/techo5_youtube.yaml` | `packages/` |
| `custom_templates/techo5_youtube.jinja` | `custom_templates/` |
| `custom_sentences/en/techo5_youtube.yaml` | `custom_sentences/en/` |

If you don't use packages yet, add this to `configuration.yaml`:

```yaml
homeassistant:
  packages: !include_dir_named packages
```

The package defines `intent_script:` entries. If your `configuration.yaml` already has an
`intent_script:` of its own, Home Assistant merges the two; if it includes a folder
(`!include_dir_merge_named`), that works too.

Restart Home Assistant once (for the new rest commands and helpers). After later edits, reloading
scripts, intent scripts, custom templates (`homeassistant.reload_custom_templates`) and
conversation (`conversation.reload`) is enough.

Which Show: a Show's Home Assistant device name, slugified, has to match its ESPHome name, as it does
unless you changed one of them. If they differ, map the satellite to the name in `yt_names` at the
top of `custom_templates/techo5_youtube.jinja`:

```jinja
{%- set yt_names = {'assist_satellite.office_show_assist_satellite': 'office_show'} -%}
```

### If you have an automation that catches every "play ..."

Home Assistant runs a sentence-trigger automation before any custom sentence, so an automation of your
own that catches every "play {query}" (for music, say) also takes "play nasa launch on youtube", and
this package's sentences never hear it. Give it these as its first actions, with `said` set to what
was said, lowercased, without the final punctuation:

```yaml
- if: "{{ said is match('.+ on youtube$') }}"
  then:
    - variables:
        channel: "{{ said is match('^(the )?channel .+ on youtube$') }}"
        what: "{{ said | regex_replace(' on youtube$', '') | regex_replace('^(the )?channel ', '') | trim }}"
    - action: script.turn_on
      target: { entity_id: script.techo5_yt_show }
      data:
        variables: { kind: "{{ 'channel' if channel else 'search' }}", q: "{{ what }}" }
    - set_conversation_response: "Looking on YouTube for {{ what }}"
    - stop: ""
```

"play channel nasa" without "on youtube" then stays with your automation; say "on youtube".

## 3. The picker dashboard (TECHO5)

In Home Assistant: **Settings > Dashboards > Add dashboard > New dashboard from scratch**, URL
`yt-picker` (or what you gave `--dashboard`). Open it, three-dot menu > **Edit dashboard** > three-dot
menu > **Raw configuration editor**, and paste `build/dashboard/yt-picker.yaml`.

Leave the Show's own settings as they are: the scripts switch its **Dashboard** to *Drawn on the
device* and its **Dashboard to show** to the picker while the tiles are up, and put both back after.

The tiles are laid out two by two in grids, which the Show draws as galleries in its two columns:
tiles 1 to 4 across the top, 5 and 6 under them, and the **More** and **Close** buttons at the bottom. For a different count, run
`configure.py --tiles 8` and set `NRESULTS=8` in `.env`.

Tapping a tile runs `script.techo5_yt_pick` with the tile's number and view. That needs a TECHO5
release whose drawn dashboard passes a tap's `data`; current ones do.

## Voice commands

| Say | Does |
|---|---|
| "play nasa launch on youtube", "play youtube nasa launch", "youtube nasa launch", "search youtube for ...", "find ... on youtube" | Six tiles of search results |
| "play channel nasa", "latest from the channel nasa", "youtube channel @NASA" | The channel's six latest uploads as tiles |
| "pick number 3", "play video 3" | Plays tile 3 of the last search |
| "next video", "skip this video" | Plays the result after the one playing |
| "more results", "more videos", "next page" (or the picker's **More** button) | The next six tiles of the same search or channel |
| "stop the video", "pause the video", "resume the video" | On the Show you spoke to |

## Settings (`.env`)

| Name | Default | Meaning |
|---|---|---|
| `LAN_IP` | (required) | Host address the port is published on |
| `PORT` | `8099` | Host port |
| `NRESULTS` | `6` | Tiles per search, 1 to 12 (match `configure.py --tiles`) |
| `SHOW_DATES` | `1` | An age badge on each tile ("5 hr ago"); costs a few seconds per search. `0` turns it off |
| `MAX_HEIGHT` | `720` | Tallest video fetched |
| `MERGE` | `0` | `1`: join separate H.264 video and audio above 360p (experimental) |
| `KIDS_MODE` | `0` | `1`: only the channels in `config/channels.json` are searched, listed and played (see [Kids mode](#kids-mode)) |
| `UPDATE_HOURS` | `24` | Update yt-dlp this often, and on every start; `0` for on start only |
| `YTDLP_CHANNEL` | `stable` | `stable`, `nightly`, or `pinned` with `YTDLP_VERSION` set to a yt-dlp release number (pinned with no version updates on stable, and logs so) |
| `ALLOW_NETS` | (none) | Networks allowed besides private and loopback ones, comma separated |
| `PUBLIC_URL` | (from the request) | The stream address the Show gets, when it must differ from the one Home Assistant used |
| `MAX_STREAMS` | `3` | Streams at once; the oldest is ended for a new one |
| `PLAYER_CLIENT` | `mweb` | yt-dlp's YouTube client; empty for yt-dlp's default |
| `PREBUFFER_CHUNKS`, `START_DELAY` | `4`, `2` | 64 KB chunks buffered before a play answers; seconds the stream is held after it |
| `CPUS`, `MEMORY` | `2`, `768M` | Container limits |

Resolver endpoints, for scripts of your own: `/search?q=`, `/channel?q=`, `/pick?search=<id or a/b>&n=`,
`/next?search=`, `/more?search=` (the next results, as a new search), `/resolve?q=` (plays the top hit at once), `/thumb/<id or a/b>/<n>.jpg`,
`/loading?t=`, `/card?t=&secs=`, `/health`. Each play answers `{"title", "url"}` for
`esphome.<show>_play_video`.

## Kids mode

For a Show a child uses: with `KIDS_MODE=1`, only the channels you list can be watched.

```json
{ "bluey": "https://www.youtube.com/@BlueyOfficialChannel", "space": "@NASA" }
```

in `config/channels.json`, then `docker compose up -d`. In kids mode:

- "play dinosaurs on youtube" searches inside the listed channels only, a few from each.
- "play channel bluey on youtube" works for a listed channel; any other channel is refused, and the
  Show says so.
- A YouTube address is refused.
- With no channels listed, nothing plays.

Kids mode is for the whole container, so every Show that uses it gets only the listed channels.

## Troubleshooting

- **403 on the Show, or the Show plays nothing**: the Show must be given the resolver's
  `/stream?s=...` address, never a `googlevideo.com` one. Google's addresses are tied to the machine
  that asked for them and refuse anything else. If HA reaches the resolver at an address the Show
  can't reach (a hostname only HA resolves, a Docker network name), set `PUBLIC_URL`.
- **"Video not available", "Sign in to confirm you're not a bot", searches return nothing**: YouTube
  changed something and yt-dlp hasn't caught up. `docker compose restart` updates it at once (the
  log shows the version before and after). If stable is behind, try `YTDLP_CHANNEL=nightly`. Some
  videos (age-restricted, members-only, region-locked, live streams) can't be played this way at all;
  live streams are left out of the tiles.
- **It takes about 10 seconds to start**: that's yt-dlp working out the video's address (YouTube's
  player challenges run in deno) and the buffer filling, plus the Show's player starting. The
  "Loading" card covers the wait. `PLAYER_CLIENT=mweb` (the default) is the fastest client found so
  far. A slow disk or CPU on the container host adds to it; the CPU limit can too.
- **Stutter at the start**: raise `PREBUFFER_CHUNKS` (64 KB each, default 4).
- **A tile says its picture won't load**: the Show can't reach `http://<resolver>/thumb/...`; check the
  address in the dashboard, and that the resolver allows the Show's network (`ALLOW_NETS`).
- **The wrong Show answers**: check that the Show's HA device name, slugified, is its ESPHome name, or
  map it in `yt_names`.
- **The Show stays on the picker settings**: they come back when the picker closes (a pick, Close, or
  the 60 second timeout). If Home Assistant restarted while the tiles were up, run
  `script.techo5_yt_close`.

## Limits

- **yt-dlp updates itself from PyPI** on start and every `UPDATE_HOURS`. YouTube changes often and an
  old yt-dlp stops working, so this is what keeps it playing; it also means the container runs a new
  yt-dlp release without anyone checking it first. `YTDLP_CHANNEL=pinned` with a version stops that,
  and then you update it yourself when YouTube breaks the pinned one.

- One picker at a time per household: a search on a second Show closes the first Show's picker.
- The slot views alternate between searches, so two searches less than a second apart can leave a
  Show on the view the other one just filled.
- Played videos are 360p for most of YouTube unless `MERGE=1`.

## Later: a TECHO5 add-on

When TECHO5's add-on API (stage 1 and 2) lands, a TECHO5 add-on front end can take the place of the
dashboard picker: voice commands handled on the device and a native picker page, with this container
staying as the resolver behind it.

## Development

```sh
python3 -m unittest discover -s tests -v     # or: python3 -m pytest tests
python3 -m py_compile resolver/*.py tools/*.py
```

`resolver/ytcore.py` holds everything that needs no network (format choice, addresses, search ids,
text) and is what the tests cover. `resolver/yt_resolver.py` is the server, `resolver/thumbs.py` the
tiles (Pillow).

## Credits and license

Created by Stoney (stoney66); this version by HuskerMinion. Stoney's original has no license file;
he agreed to this version being MIT licensed, "Copyright (c) 2026 HuskerMinion and Stoney (stoney66)"
(see [LICENSE](LICENSE) and [NOTICE](NOTICE)). Thank you, Stoney.
