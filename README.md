<p align="center">
  <img src="screenshots/vimpel-banner.svg" alt="vimpel" width="600">
</p>

<p align="center">
  <strong>a standalone cli chat app for an AI assistant</strong><br>
  terminal UI (pi-tui) + python backend<br>
  <code>http://127.0.0.1:8800</code>
</p>

<p align="center">
  <strong>⚠ alpha software</strong>, expect bugs, breaking changes, and rough edges
</p>

## structure

```
vimpel/
├── src/               # the tui, one file per job
│   ├── index.ts       # key handling, commands, boot, the glue
│   ├── chat.ts        # the transcript: messages, tool cards, reasoning
│   ├── composer.ts    # the input box and its suggestions
│   ├── picker.ts      # every picker (models, agents, sessions, ...)
│   ├── client.ts      # rest + sse to the backend
│   ├── layout.ts      # the one set of rail glyphs (rail(), railRow(), ...)
│   └── ...            # settings, permissions, plan, receipts, stats, theme, ...
├── backend/           # python chat server, stdlib only
│   ├── server.py      # http server and request handling
│   ├── tools.py       # tool registry the model can call
│   ├── providers.py   # model providers and model selection
│   ├── config.py      # config and data folder resolution
│   ├── workspace.py   # per-chat workspaces and file access
│   ├── search.py      # web search and page fetch (local addresses blocked)
│   ├── pdf.py         # pdf extraction
│   ├── patcher.py     # applying patches
│   ├── render.py      # rendering helpers
│   ├── pyexec.py      # python + shell steps for the model (source goes in on stdin)
│   ├── desktop.py     # desktop control (click/type/key need approval)
│   ├── touchpoint.py  # /tpt: per-chat desktop grants, the model lock, the audit log
│   ├── screen.py      # screenshots, also the fallback for desktop.py
│   ├── agents.py      # agents: ~/agents/<name>, the .soul folder, bindings
│   ├── status.py      # the live "what is it doing" line for a reply
│   ├── timing.py      # per-reply timing to the server's terminal
│   ├── checkpoints.py # workspace snapshots for /rewind
│   ├── commands.py    # custom slash commands from <data>/commands/*.md
│   ├── hooks.py       # lifecycle hooks from <data>/hooks/<event>/
│   └── cli.py         # headless mode: vimpel -p "prompt"
├── install.sh         # installer for ~/.local
├── package.json       # frontend dependencies & scripts
└── tsconfig.json      # typescript config for src/
```

## quick start

```bash
# install globally to ~/.local
./install.sh

# run the tui
vimpel

# run server only (for debugging)
vimpel server start
vimpel server status
vimpel server logs
```

## commands

| command | what it does |
|---------|-------------|
| `./install.sh` | install to `~/.local` (keeps your data) |
| `./install.sh --uninstall` | remove the app, keep data |
| `./install.sh --purge` | remove app and all data |
| `./install.sh --prefix DIR` | install somewhere other than `~/.local/share/vimpel` |
| `vimpel` | open the terminal ui (same as `wtav`) |
| `vimpel server start\|stop\|restart\|status\|logs` | manage the backend service |
| `bun install` | install frontend dependencies |
| `npm run dev:server` | run the python backend for development |
| `npm run dev:tui` | run the tui for development |
| `python backend/server.py [--port 8800] [--selftest]` | run the server directly |
| `bunx tsc --noEmit` | typecheck the frontend |
| `vimpel -p "prompt"` | headless run, no tui (`--json`, `--yolo`, `--sid`, `--cwd`, `--mode`) |

## slash commands

type `/` in the composer to open the menu. here is every listed command:

| command | what it does |
|---------|-------------|
| `/new` | fresh chat, fresh start |
| `/incognito` | secret chat, not saved anywhere |
| `/sessions` | dig up an old chat |
| `/history` | pick an old prompt, tweak it, send it again |
| `/find <text>` | hunt for text in this chat |
| `/again` | say the last thing again |
| `/stop` | hit the brakes on this reply (press and hold esc, see below). also ends a `/tpt` grant |
| `/queue` | see or clear what's waiting its turn |
| `/aside` | quick side question, won't clutter this chat |
| `/shell <command>` | run a shell command here, show the output |
| `/image` | attach a picture: `/image <path>`, `/image drop <n>`, `/image clear` |
| `/model` | pick who answers next. works mid-reply too: the pick lands on the model's next step |
| `/agent` | start a chat with an agent: `/agent <name>`, `/agent add <name>`, `/agent default <name>` |
| `/tuning` | how hard it thinks, and how fast it goes (`off\|low\|medium\|high\|hypercode\|0-4`) |
| `/settings` | the on/off bits: what shows, and how |
| `/depth` | tool detail for this chat: hide, show or expand |
| `/thinking` | show or hide the reasoning |
| `/progress` | the plan: next, finish, edit, clear |
| `/behave` | how it acts — `default` · `auto` · `accept-edits` · `plan` — and how it replies — `default` · `explanatory` · `concise`. bare `/behave` opens the list |
| `/tpt <task>` | let it use your desktop for that task: turns on desktop control for 15 min, locks this chat to the vision model, and sends the task. see [computer use](#computer-use) |
| `/tpt on [minutes] [observe\|navigate\|input]` | turn desktop control on with a time limit and the scopes you pick, without sending a task |
| `/tpt off` | end desktop control and release the model lock |
| `/tpt` | show whether desktop control is on, and how long is left |
| `/output` | expand or squish tool output |
| `/rewind` | put the workspace back to how it was before a turn. see [rewind](#rewind) |
| `/scroll` | switch between terminal scrolling and the app's own viewport |
| `/copy` | grab the last code block |
| `/copy-reply` | grab the last reply |
| `/context` | what's stuffed in the context window |
| `/stats` | tokens and prompts per day |
| `/insights` | usage limits: 5-hour window, the week, this chat |
| `/level` | how much insight to show: glance, steady, deep, full, off |
| `/reset-insights` | wipe insights for `5h`, `week`, `session`, or `all` |
| `/help` | the full list |
| `/exit` | bye for now, vimpel out |
| `/quit` | bye for now, vimpel out |

`/reset-insights 5h` clears only the last five hours of entries and leaves older ones alone. that resets the five-hour meter and leaves the week meter as it was.

## agents

an agent is a folder in `~/agents/<name>/`. that folder is the workspace the chats bound to it work in, and `.soul/` is how it acts:

```
~/agents/<name>/
├── .soul/
│   ├── identity.md     # who it is
│   ├── personality.md  # how it talks
│   └── user.md         # who it's talking to
├── .sessions/<sid>/    # one folder per chat bound to this agent
└── ...                 # files the chat writes land here too
```

- the `.soul/*.md` files are read in name order and replace the free-form `system` text from `config.json`. 24 KB together, 12 KB each, the rest is cut. the harness rules (tools, safety, the script runner) are still added, so a soul changes how it acts, not what it may touch
- `/agent <name>` starts a chat with that agent, `/agent` alone opens the picker, `/agent add <name>` makes the folder with a starter soul, `/agent default <name>` picks the one new chats start on
- which chat belongs to which agent lives in `<data>/agent_bindings.json`, and the default agent in `<data>/default_agent`
- `AGENTS_ROOT` moves all of it (default `~/agents`), `AGENT_DEFAULT` overrides the default agent

## custom slash commands

every markdown file in `<data>/commands/` becomes a slash command. optional front matter gives it a description; `$ARGUMENTS` in the body is replaced by whatever was typed after the command name.

```markdown
---
description: review the current diff
---
look at the diff and list the problems, worst first. $ARGUMENTS
```

drop that at `~/.pcchat/commands/review.md` and `/review the auth bit` sends the prompt. `.md`, `.txt` and `.prompt` all work; names are lowercase `[a-z0-9_-]`, up to 32 chars. `GET /api/commands` lists them.

## hooks

an executable script in `<data>/hooks/<event>/` runs on that event. the payload arrives as JSON on stdin, the event and chat id are in the environment, and cwd is the chat's workspace. ten second timeout, best-effort: a broken hook can block its own tool call but never crashes the agent.

| event | when | what it can do |
|-------|------|----------------|
| `turn_start` | before a reply is generated | log, or warm something up |
| `pre_tool` | before a tool runs | exit 2 blocks the call; stdout is the reason the model sees |
| `post_tool` | after a tool ran | stdout is appended to the tool result |
| `turn_end` | after a reply finished | log, notify, cleanup |

```sh
mkdir -p ~/.pcchat/hooks/pre_tool
cat > ~/.pcchat/hooks/pre_tool/no-rm.sh <<'EOF'
#!/bin/sh
grep -q '"rm -rf' && { echo "don't rm -rf, ask the user"; exit 2; }
EOF
chmod +x ~/.pcchat/hooks/pre_tool/no-rm.sh
```

## rewind

a snapshot of the workspace is taken before each turn, content-addressed under `<workspace>/.checkpoints/blobs` so an unchanged file is never copied twice. `/rewind` picks one and puts the files back: changed files are rewritten, files added since are removed. the last 30 snapshots are kept per chat, and `attachments/`, `library/`, `artifacts/` and `session.json` stay out of it.

## running python

`run_python` feeds the source to `python3 -` on stdin. no file is written, so an agent's folder never fills up with throwaway `.py` scraps.

- cwd is the chat's workspace, so relative paths read and write there
- a `filename` only names the notebook cell and the step in the ui
- a script that uses `__file__` is the one exception: it gets a real file in `<data>/runs/<workspace-name>/`, and that file is removed right after the run

## permission rules

the per-session "always allow" list answers the approval question for one chat. for rules that hold everywhere, put glob patterns in `<data>/features.json`:

```json
{"permissions": {"allow": ["read_file", "run_python:*", "write_file:/home/mari/vimpel/**"],
                 "deny":  ["bash:*rm -rf*", "mcp_*", "write_file:/etc/**"]}}
```

a rule is `tool` or `tool:target` and either half may be a glob, matched against the tool name and the same pattern the approval prompt shows (`run_python:print(1)`, `write_file:/path`). `allow` skips the question; `deny` blocks the call outright — no prompt, no remembering it — and the model just gets back the rule that stopped it. `GET`/`POST /api/permissions` reads and writes the lists.

## development

```bash
# install frontend dependencies
bun install

# run backend server
npm run dev:server

# run tui (in another terminal)
npm run dev:tui
```

### tests

```bash
python3 backend/server.py --selftest   # the server's own checks
bunx tsc --noEmit                      # typecheck the tui
```

## uninstall

```bash
./install.sh --uninstall        # remove app, keep data
./install.sh --purge            # remove app and all data
```

## how it works

- **backend** (`backend/server.py`): python http server on `http://127.0.0.1:8800`
  - handles chat, tools, file operations, model providers
  - runs as a systemd user service (optional, via install.sh)

- **frontend** (`src/`): typescript terminal ui using [pi-tui](https://github.com/earendil-works/pi-tui)
  - connects to the backend over rest + sse
  - renders chat, composer, permissions, plan, receipts, etc.

### stopping a response: hold esc

- first esc press shows a **"hold esc to stop"** hint
- keep esc held (key repeat has to register at least 3 presses over about 450 ms) and the response stops
- a single tap does nothing destructive
- the hold time is the `ESC_HOLD_MS` constant in `src/index.ts`
- stopping also ends any live `/tpt` grant, so desktop control and the model lock go with it

### switching model mid-reply

`/model` while a reply is running doesn't stop it. the picker title reads `model · next step`, the pick is pushed to the server, and the next step of the reply (the next model call) goes to the new model — same transcript, same context. a toast says `model: X · next step` so you know it landed. picking an agent still waits for the reply to finish, since that starts a new chat.

### toasts

toasts sit at the very bottom, under the composer and its chips line, on the same rail as the receipt:

```text
 ┃ > ▊
 ┣━ 20:39 · think mid · auto
 └─ + model: NVIDIA Nemotron
```

the toast area takes zero rows when nothing is showing, so nothing shifts when one appears or goes away.

### resume and live sync

- on start the tui asks: pick up the last chat (or any recent one) or start fresh. closing the window by accident costs nothing
- a reply keeps running on the server when the window goes away. attaching again replays the transcript plus the events of the run so far (tool calls, streaming text), then keeps following it live
- every open chat holds one subscription to `/api/events/<sid>`. a message sent from another vimpel pointed at the same server (set `OC_URL` on the second computer, bind with `VIMPEL_HOST`) shows up here as it happens, and this tui follows that reply too

## computer use

vimpel can look at your desktop and act on it: take screenshots, click, type, and press keys in your desktop apps. it's off until you turn it on in a chat with `/tpt`. nothing is on by default, and each chat has its own grant.

> ⚠ **it can see what's on your screen.** when computer use is on, the model can take screenshots of your desktop, which includes every open window: messages, documents, and anything else visible, such as passwords or private chats. only turn it on when you're comfortable with that, and close sensitive windows before asking it to do anything.

### turning it on: `/tpt`

- `/tpt <what you want>` turns it on for 15 minutes with the observe and navigate scopes, then sends your text as the first message. the chat is locked to the vision model while it's on
- `/tpt on [minutes] [observe|navigate|input]` turns it on without sending anything. the time is 1–60 minutes, and anything over 60 is capped at 60
- the scopes:
  - `observe`: look at the desktop (state and screenshots)
  - `navigate`: focus windows, open apps, place the chat window, move the cursor and scroll
  - `input`: click, type and press keys. asked for by name, since it's the only scope that acts in your apps
- `/tpt off` ends it. so do the timer running out, stopping the reply, and a restart of the server, which clears all grants
- `/tpt` on its own shows what's on and how long is left

### what it won't do

- **every click, type, key press and app launch asks first.** auto mode doesn't skip these, and "always allow" isn't saved for them
- **focus lock.** an input action is refused if the focused window has changed since you were asked about it
- **block list.** no screenshots and no input while a password manager (keepassxc, bitwarden, 1password, seahorse) or an auth prompt is focused
- **terminals.** typing into a terminal is off, since that's shell access by another name. set `TP_TERMINAL_INPUT=1` to allow it. clicks are still allowed
- **rate limit.** at most 20 input actions a minute per chat
- **no focused window, no action.** if vimpel can't read the focused window, input and screenshots are refused

### what it logs

every decision goes to `touchpoint.log` in your data folder: grants, allows, denials, and revokes. typed text is logged as a character count only, never the text itself. the log stays on your machine.

### the vision model

- while a `/tpt` grant is live, the chat is locked to `nim-nemotron-vl` (NVIDIA Nemotron 3.5 Super VL). the model you picked in `/model` is ignored until the grant ends, and its saved setting is left alone
- that model has to be in your `models` list in `config.json` with `"id": "nim-nemotron-vl"`. without it, the reply fails with "The selected chat model could not be resolved"
- screenshots go to the model as images, so the model has to accept image input. a text-only model can't use computer use

### where screenshots go

- screenshots come from `backend/screen.py`, which is also the fallback when `desktop.py` can't do a step on its own
- click, type, and key actions go through `backend/desktop.py` and always ask for approval before they run
- **screenshots go to your model provider.** they're sent to whichever provider the active model belongs to (openai, anthropic, gemini, or an openai-compatible url you set). they aren't processed locally. whether a provider uses that data for model training depends on that provider's data policy and your account settings with them, and it can differ between providers and plans. check the policy for each provider whose key you use before turning computer use on. if the url points at a server you run yourself, the screenshots stay on your own machines.

> ⚠ **real alpha, hyprland only.** right now computer use expects hyprland. on other window managers or desktops it will likely misbehave or do nothing. expect rough edges, and try it somewhere harmless first.

## requirements

- python 3.10+
- node.js 18+
- npm, bun (frontend deps) and rsync

## data folder

all persistent data lives in `$VIMPEL_DATA_DIR`, else `$PCCHAT_DATA`, else `~/.pcchat/`. the launcher sets the first one to `~/.local/state/vimpel/`, and a pre-rename `~/.pcchat` folder gets moved over there once (see `config.py`):

```
~/agents/<name>/           # the agents: workspace + .soul. see [agents](#agents)
~/.pcchat/                 # or ~/.local/state/vimpel/ when launched via vimpel
├── agent_bindings.json    # which chat belongs to which agent
├── default_agent          # the agent new chats start with
├── workspaces/            # chats with no agent yet
│   └── <session_id>/
│       ├── session.json   # transcript, notebook cells, chat metadata
│       ├── attachments/   # uploads for this chat
│       ├── library/       # files this chat saved to the library
│       └── <other files>  # what the chat worked on
├── runs/                  # throwaway scratch for __file__ scripts, one folder per workspace
├── commands/              # custom slash commands (*.md)
├── hooks/<event>/         # lifecycle hooks
├── features.json          # permission rules
├── knowledge.sqlite3      # local knowledge base
├── memory/                # durable memories (markdown files)
├── config.json            # user settings
├── projects.json          # project notes
├── usage.json             # token/usage tracking
├── settings.json          # ui settings from /settings
├── touchpoint.log         # desktop control audit log (/tpt)
└── prefs.json             # ui preferences
```

on a brand new computer, `~/.pcchat/` and `~/agents/default/` get created on first run. the server starts, the tui connects, and your first chat works in `~/agents/default/` with its conversation folder at `~/agents/default/.sessions/<session_id>/`. a chat that never picked an agent keeps its folder under `workspaces/<session_id>/`.

## config.json

runtime settings. most can be changed from the settings panel; edit the file directly for model definitions.

### top-level keys

| key | type | description |
|-----|------|-------------|
| `thinking_level` | int (0–4) | how much reasoning effort the model uses. 0 = off, 4 = max. |
| `username` | string | display name for the user account. |
| `version` | string | internal version marker. |
| `auto` | bool | auto mode on/off. |
| `system` | string | system prompt sent to every model. |
| `max_steps` | int (1–500) | max tool steps per turn. |
| `shell_timeout` | int (1–86400) | max seconds a shell command runs. |
| `research_depth` | string | `"standard"` or `"deep"`. |
| `search_provider` | string | `"auto"`, `"ddg"`, `"brave"`, `"google"`. |
| `web_search` | bool | enable web search tool. |
| `use_memory` | bool | enable memory tool. |
| `openai` | object | default openai-compatible settings: `{ "model": "..." }`. |
| `models` | array | **model definitions** (see below). |
| `alias` | string\|null | optional display alias for the active model. |

### model definitions (`models` array)

each entry defines a model you can pick in the ui. max 50 entries.

```json
{
  "id": "a1b2c3",          // short unique id (auto-generated if missing)
  "alias": "My Model",     // display name in the picker (max 40 chars)
  "name": "internal name", // optional internal name (max 60 chars)
  "backend": "openai",     // required: "openai" | "anthropic" | "gemini"
  "model": "gpt-4o",       // model identifier the API expects
  "url": "https://...",    // optional base URL (openai-compatible only)
  "key_env": "MY_API_KEY", // optional env var name holding the API key
  "ctx": 128000            // context window in tokens (0 = unknown)
}
```

**rules:**
- `backend` must be one of `openai`, `anthropic`, `gemini`
- `alias` and `model` are required, `url`, `key_env`, `ctx` are optional
- `key_env` must be a valid environment variable name (letters, digits, underscore, not starting with a digit). the value gets read from the process environment at runtime. **never put secrets in config.json**
- `url` must start with `http://` or `https://` if provided
- `ctx` is clamped to 0–100,000,000
- duplicate `id`s get deduped, and a missing `id` gets a random 6-char hex

### example

```json
{
  "thinking_level": 3,
  "username": "dev",
  "auto": true,
  "system": "you are a helpful assistant.",
  "max_steps": 2000,
  "shell_timeout": 1600,
  "research_depth": "standard",
  "search_provider": "ddg",
  "web_search": true,
  "use_memory": true,
  "openai": { "model": "gpt-4o-mini" },
  "models": [
    { "alias": "gpt-4o", "backend": "openai", "model": "gpt-4o", "url": "https://api.openai.com/v1", "key_env": "OPENAI_API_KEY", "ctx": 128000 },
    { "alias": "claude sonnet 4", "backend": "anthropic", "model": "claude-sonnet-4-20250514", "key_env": "ANTHROPIC_API_KEY", "ctx": 200000 },
    { "alias": "gemini 2.5 flash", "backend": "gemini", "model": "gemini-2.5-flash", "key_env": "GEMINI_API_KEY", "ctx": 1000000 },
    { "alias": "local llama", "backend": "openai", "model": "llama-3.1-8b", "url": "http://localhost:11434/v1", "ctx": 128000 },
    { "id": "nim-nemotron-vl", "alias": "NVIDIA Nemotron 3.5 Super VL 120B A12B", "backend": "openai", "model": "nvidia/nemotron-3.5-super-vl-120b-a12b", "url": "https://integrate.api.nvidia.com/v1", "key_env": "NVIDIA_API_KEY", "ctx": 128000 }
  ],
  "alias": "gpt-4o"
}
```

### .env fallbacks

for simple setups you can skip `models` entirely and use `.env` instead:

```
BACKEND=openai
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_MODEL=gpt-4o
OPENAI_API_KEY=sk-...
```

the `models` array in config.json wins when it's there.

## config (env)

- `VIMPEL_PORT`: override server port (default 8800; also reads `PCCHAT_PORT`, then `PORT`)
- `VIMPEL_HOST`: bind address (default 127.0.0.1; set `0.0.0.0` to reach the server from other machines)
- `VIMPEL_DATA_DIR`: data folder (default `~/.pcchat`; old `PCCHAT_*` names still work)
- `OC_URL`: backend url for the tui (default http://127.0.0.1:8800)
- `VIMPEL_URL`: backend url for `vimpel -p` (the cli side)
- `VIMPEL_ORIGINS`: comma-separated extra origins allowed to talk to the api
- `AGENTS_ROOT`: where the agent folders live (default `~/agents`)
- `AGENT_DEFAULT`: the agent new chats start with, beats `<data>/default_agent`
- `NTFY_URL`: ntfy topic url; a push goes out when a reply finishes
- `FETCH_BACKEND`: `auto`, `playwright` or `plain` — how `fetch_page` renders a page
- `TP_TERMINAL_INPUT`: set to `1` to let `/tpt` type into terminals (off by default)
- installed to `~/.local/share/vimpel/`

## screenshots

### home screen

![home screen](screenshots/home.png)

### command picker

![command picker](screenshots/command.png)

### autocompletion

![autocompletion](screenshots/atautocompletion.png)

### normal picker

![normal picker](screenshots/picker.png)

### thinking slider

![thinking slider](screenshots/thinkerslider.png)

### beta stats view

![beta stats](screenshots/stats.png)
