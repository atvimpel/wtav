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
├── src/
│   ├── index.ts       # the tui: composer, chat bar/chips, toasts, key handling
│   └── layout.ts      # the one set of rail glyphs (rail(), railRow(), ...)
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
│   ├── pyexec.py      # python execution for the model
│   ├── desktop.py     # desktop control (click/type/key need approval)
│   ├── screen.py      # screenshots, also the fallback for desktop.py
│   ├── agents.py      # agents
│   ├── status.py      # status
│   └── timing.py      # timing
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
| `npm run install:frontend` | install frontend dependencies |
| `npm run dev:server` | run the python backend for development |
| `npm run dev:tui` | run the tui for development |
| `python backend/server.py [--port 8800] [--selftest]` | run the server directly |
| `bunx tsc --noEmit` | typecheck the frontend |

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
| `/stop` | hit the brakes on this reply (press and hold esc, see below) |
| `/queue` | see or clear what's waiting its turn |
| `/aside` | quick side question, won't clutter this chat |
| `/shell <command>` | run a shell command here, show the output |
| `/image` | attach a picture: `/image <path>`, `/image drop <n>`, `/image clear` |
| `/model` | pick who answers next |
| `/agent` | start a chat with an agent: `/agent <name>`, `/agent add <name>`, `/agent default <name>` |
| `/tuning` | how hard it thinks, and how fast it goes (`off\|low\|medium\|high\|hypercode\|0-4`) |
| `/settings` | the on/off bits: what shows, and how |
| `/depth` | tool detail for this chat: hide, show or expand |
| `/thinking` | show or hide the reasoning |
| `/progress` | the plan: next, finish, edit, clear |
| `/approvals` | ask before each tool runs, or just let it rip |
| `/output` | expand or squish tool output |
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

## development

```bash
# install frontend dependencies
npm run install:frontend

# run backend server
npm run dev:server

# run tui (in another terminal)
npm run dev:tui
```

### tests

a mock backend lets the tui run without the real server:

```bash
python3 mock-server.py            # serves on 8899
python3 run-tests.py              # runs every scenario against a server of its own
python3 run-tests.py pickers      # one scenario
node --import tsx --test tests/fixes.test.ts   # unit tests
```

the mock server has the same endpoints and sse event shapes as the real one (`echo`, `start`, `delta`, `calls`, `tool`, `usage`, `title`, `final`, `plan`, `approve`, `turn_end`). `drive.py` runs the tui in a real pty and records what it wrote, and `render.mjs` replays that through a terminal emulator so the test can check what the screen showed.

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
- the hold time is tunable with `ESC_HOLD_MS`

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

vimpel can look at your desktop and act on it: take screenshots, click, type, and press keys in your desktop apps.

> ⚠ **it can see what's on your screen.** when computer use is on, the model can take screenshots of your desktop, which includes every open window: messages, documents, and anything else visible, such as passwords or private chats. only turn it on when you're comfortable with that, and close sensitive windows before asking it to do anything.

- screenshots come from `backend/screen.py`, which is also the fallback when `desktop.py` can't do a step on its own
- click, type, and key actions go through `backend/desktop.py` and always ask for approval before they run
- **it needs a vision model.** screenshots go to the model as images, so the model you pick has to accept image input. a text-only model can't use computer use.
- **screenshots go to your model provider.** they're sent to whichever provider the active model belongs to (openai, anthropic, gemini, or an openai-compatible url you set). they aren't processed locally. whether a provider uses that data for model training depends on that provider's data policy and your account settings with them, and it can differ between providers and plans. check the policy for each provider whose key you use before turning computer use on. if the url points at a server you run yourself, the screenshots stay on your own machines.

> ⚠ **real alpha, hyprland only.** right now computer use expects hyprland. on other window managers or desktops it will likely misbehave or do nothing. expect rough edges, and try it somewhere harmless first.

## requirements

- python 3.10+
- node.js 18+
- npm

## data folder

all persistent data lives in `$VIMPEL_DATA_DIR`, else `$PCCHAT_DATA`, else `~/.pcchat/`. the launcher sets the first one to `~/.local/state/vimpel/`, and a pre-rename `~/.pcchat` folder gets moved over there once (see `config.py`):

```
~/.pcchat/                 # or ~/.local/state/vimpel/ when launched via vimpel
├── workspaces/            # one folder per chat session
│   ├── <session_id>/
│   │   ├── session.json   # transcript, notebook cells, chat metadata
│   │   ├── attachments/   # uploads for this chat
│   │   ├── library/       # files this chat saved to the library
│   │   └── <other files>  # anything a script wrote here
│   └── _shared/
│       └── library/       # library files shared by every chat
├── knowledge.sqlite3      # local knowledge base
├── memory/                # durable memories (markdown files)
├── config.json            # user settings
├── projects.json          # project notes
├── usage.json             # token/usage tracking
└── prefs.json             # ui preferences
```

on a brand new computer, `~/.pcchat/` gets created on first run with the workspace structure above. the server starts, the tui connects, and your first chat gets its own folder under `workspaces/<session_id>/`.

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
    { "alias": "local llama", "backend": "openai", "model": "llama-3.1-8b", "url": "http://localhost:11434/v1", "ctx": 128000 }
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
- `ESC_HOLD_MS`: how long esc has to be held before the response stops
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
