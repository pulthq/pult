<p align="center"><img src="media/logo.svg" width="84" height="84" alt=""></p>

<h1 align="center">Pult</h1>

<p align="center"><b>The universal remote for AI agents — in Telegram.</b><br>
Claude Code, Codex, DeepSeek in one app: one model does the task, another checks it, and you decide from your phone.</p>

<p align="center">
  <a href="https://github.com/pulthq/pult/actions/workflows/tests.yml"><img src="https://github.com/pulthq/pult/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <a href="https://github.com/pulthq/pult/releases"><img src="https://img.shields.io/github/v/release/pulthq/pult?label=release&color=2f6fcf" alt="release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-555" alt="MIT"></a>
</p>

<p align="center"><a href="#at-a-glance">At a glance</a> · <a href="#install">Install</a> · <a href="#how-it-works">How it works</a> · <a href="#what-you-get">What you get</a> · <a href="guide/usage.md">Guide</a> · <a href="README.ru.md">Русский</a></p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="media/hero.en.dark.gif">
    <img src="media/hero.en.gif" width="380" alt="The app inside Telegram, step by step — one model does the task, another checks it, back to the doer: Home with two tasks running, one on Opus and one on DeepSeek; a project's settings with its model to pick — Claude, Codex, DeepSeek, GLM, Kimi or your own; DeepSeek's outcome with Second opinion · Codex; Codex reading what the task changed; its two findings, each at its place in the code; a tap on Send to DeepSeek">
  </picture>
</p>

Pult is an app inside Telegram for the AI agents on your computer. From your phone, give a task to Claude Code — on
Claude's models, or on DeepSeek, GLM or Kimi with a key of yours — or to Codex on your ChatGPT plan, and when it's done,
let Codex read what Claude changed:
its findings go back to the session in one tap. When an agent stops to ask, your phone rings, and your answer reaches
the session — even the tab open in VS Code. Pult runs on your computer, macOS, Linux or Windows, and opens no port to
the network. *Pult* is Russian for a remote control.

## At a glance

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="media/glance.en.dark.png">
    <img src="media/glance.en.png" width="560" alt="Three things in one. An app inside Telegram: whose move, the whole session live, allow or answer from the phone, voice and files. Any agent, any model: every session — VS Code tabs, a terminal, the phone; who does the task — Claude, Codex, DeepSeek or your own; the model and the effort; which model did what. Models work together: a second opinion — Codex reads what changed; its findings back to the doer in one tap; a default doer for each project; a project's code goes to another vendor only where you allow it">
  </picture>
</p>

Each with its screen: [what you get](#what-you-get). The rest, from ticks on your message to `pult run`:
**[the guide](guide/usage.md)**.

## Install

```
git clone https://github.com/pulthq/pult.git && cd pult && ./install.sh
```

About ten minutes for the chat — the calls, your answers and new tasks — with a Telegram bot of your own; on Windows
the installer is `install.ps1`. The app needs a small Linux server of yours with a domain and HTTPS: about an hour
more if you already run one ([deploy/relay](deploy/relay/README.md)). Codex and the other vendors are optional: Pult
finds Codex where ChatGPT for Mac or the `codex` command is installed, and a vendor's key goes into the app's Settings.
macOS, Linux and Windows: **[the details](guide/install.md)**.

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="media/steps.en.dark.png">
    <img src="media/steps.en.png" width="560" alt="1. Give the task to any model: from the phone, or as usual in VS Code or a terminal — Pult picks up every session. 2. Your phone rings only when needed: a permission, a question, a result to check — the answer lands even in the open VS Code tab. 3. Another model checks it: Codex reads what the task changed, its findings go back to the doer in one tap">
  </picture>
</p>

Every agent works in its own program, signed in as you: Claude Code with your Claude plan, Codex with your ChatGPT
sign-in. Pult doesn't stand in front of them — it drives them. Claude Code's hooks bring every session to Pult, the
ones you opened before leaving too, so there is nothing to start; a permission request races the dialog on the
computer, and whichever answer comes first decides. Another vendor's model works inside Claude Code, in the sessions
Pult starts; Codex does a task in a sandbox of the project's folder, and reads a task's changes in a read-only one.
If Pult isn't running, they all behave as if it weren't there. The paths, with diagrams: [ARCHITECTURE.md](ARCHITECTURE.md).

## What you get

An app inside Telegram is the main screen; the chat is for the calls. The app needs a small server of yours
([deploy/relay](deploy/relay/README.md)); without it, the chat still carries the calls, your answers and new tasks.

### Whose move, at a glance

What runs right now, each task with its model, then what waits for you — answer a permission or a question right
there. A finished task stays until you mark it **Reviewed**. A line along each card's bottom edge shows how full the
task's context is, red when the agent is about to compact the conversation.

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="media/f-home.en.dark.png"><img src="media/f-home.en.png" width="330" alt="Home in the app: the tasks running now in green, each with its model — one on Opus 5.5, one on DeepSeek · v4-pro — and a long command; what happened while you were away; then, warm, your move: Claude asks a question"></picture></p>

### Any model does the task

Each project belongs to one model — Claude, Codex on your ChatGPT plan, or DeepSeek, GLM or Kimi with your key — and
it does every task of that project. You pick it in the project's settings and change it there while nothing runs; the
tasks of the model before stay, read only. DeepSeek, GLM and Kimi work inside Claude Code; Codex works in its own
program, in a sandbox of the project's folder, and asks only to leave it. The turns, the cards, the permissions and the
outcome are the same for all of them, and every card names the model that did the work. DeepSeek, GLM, Kimi and your
own model each work in a Claude Code home of their own: your global instructions and memory don't go to them,
and their work doesn't go to Claude — even the small Claude helper that writes result lines and tags stays out of such
a project unless you switch it on; its Telegram topic can get only "done", without the task's words.

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="media/f-who.en.dark.png"><img src="media/f-who.en.png" width="330" alt="Project settings in the app with the sheet The project's model open: Claude on your plan, Codex — OpenAI's own agent on your ChatGPT plan, DeepSeek inside Claude Code, GLM and Kimi grey until their key is in Settings, Local model until it is turned on"></picture></p>

### A model of your own

Ollama on this computer, or on another one through a tunnel — free, and the code stays home. It takes a project like
any other model; the Local model tab in Resources shows that server's disk and graphics card and what each model
takes, unloads, removes and downloads models, with the download's progress on Home too. Each model has its own
settings — the system prompt, the context length with the graphics card it would take, the temperature — written into
the model itself, with a way back to how it was.

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="media/f-local.en.dark.png"><img src="media/f-local.en.png" width="330" alt="Resources in the app, the Local model tab: the server's disk — 150 GB free, the models' 17.9 GB and the room for new ones with 60 GB kept free — its graphics card with no model loaded yet, and the models by their weights: gemma4:12b with its 32k copy that adds 0 GB, then qwen3.5:9b"></picture></p>

With ComfyUI on that computer too, a small gateway beside it (`deploy/comfy-gate/`) gives Resources a ComfyUI tab:
pictures and music — Z-Image-Turbo, FLUX.2 klein, ACE-Step 1.5 for songs — downloaded from a verified list with each
file's checksum checked, removed, made the main one, tried on the spot; before any download, the disk keeps its reserve
and all models together stay within the server's cap.

### Another model checks it

Under an outcome, **Second opinion · Codex**: OpenAI's agent, on your ChatGPT subscription, reads what the task
changed — with your request and the report, so what was done on purpose isn't taken for a bug. A finding opens the
change at its line and has a tick; **Send to Claude** — or to DeepSeek, whoever did the task — hands the ticked ones
back to it. Then **Check the fixes · Codex** says of each finding: fixed, left, or deliberate.
A task Codex did is read by Claude the same way — with nothing but reading tools.

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="media/f-second.en.dark.png"><img src="media/f-second.en.png" width="330" alt="A second opinion in the app: under the outcome of a task done on Opus 5.5, Codex on GPT-5.6-Sol found two things in five seconds, each with its priority, its place in the project and what to do; the buttons Reviewed and Send to Claude"></picture></p>

### The whole session in your pocket

The conversation live, the outcome with ready replies taken from the agent's own message, the model and the context
by the field. Slide a message to copy it with its formatting. Under the outcome — **Changes**: what the task changed,
from git, file by file and line by line.

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="media/f-session.en.dark.png"><img src="media/f-session.en.png" width="330" alt="A session in the app: Claude's report, its question, the outcome card waiting for you with three ready replies and the turn's files"></picture></p>

### Tasks sorted by Claude

Every task gets a section of the project and a topic in it — nothing to set up. Tap a section to see only its tasks,
tap the tags to correct them, and your corrections teach Claude. In Telegram they end each result as hashtags.

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="media/f-tags.en.dark.png"><img src="media/f-tags.en.png" width="330" alt="A project in the app: its sections on top with how many tasks in each, a task that waits for you with its tags and ready replies, the tasks running"></picture></p>

### Find anything that was said

The search on Projects reads what was said, not only the titles: your messages, the models' replies and the projects'
documents, in every task of every project — the VS Code tabs' and the terminal's too. A place it found opens the task
right there, the word marked; **Only my words** finds what you wrote. The index stays on this computer and only you
read what it finds — no model sees it. A folder not worth searching — a toolchain, a data dump — ask Claude to leave
out: it lists it in the project's `.pultignore`.

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="media/f-search.en.dark.png"><img src="media/f-search.en.png" width="330" alt="Projects in the app, searching for a word: no title has it, but it was said in two tasks — your message in one, Claude's reply in the other, the word marked — and it is in a document of the project"></picture></p>

### Your plan's pace

Each limit against the even pace, with a forecast: on pace, under or over — and when it would run out.

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="media/f-pace.en.dark.png"><img src="media/f-pace.en.png" width="330" alt="Resources in the app: the week's curve against the even pace, the forecast and how many sessions worked at once"></picture></p>

### Files both ways

Forward documents to a project's topic — they land in the project. What the agent made comes back with a tap, and a
file it links to opens right in the app: a page, code at the very line, a picture or a folder.

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="media/f-files.en.dark.png"><img src="media/f-files.en.png" width="330" alt="Files of a turn: the files the agent made or changed, to tick and send to Telegram one by one or as one archive"></picture></p>

### A new project from the phone

An empty folder with git, a `CLAUDE.md` written from your words, or a clone — its topic appears at once.

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="media/f-newproject.en.dark.png"><img src="media/f-newproject.en.png" width="330" alt="New project in the app: a name, its folder, where to put it and how to start: empty, with a description or from GitHub"></picture></p>

### Pult looks after itself

Every part in one table: the computer, the app and its server, this phone's copy, the VS Code tabs, the hooks,
Claude Code. A new release goes in with one tap (macOS, Linux) and your app server follows
([once: `install.sh --auto`](deploy/relay/README.md#updates)); a Claude Code version VS Code has downloaded is
checked here before your tabs move to it — and the tasks from the app move to it too, a day or so after it's out instead
of waiting for a Pult release — and a new Codex against its own protocol before its first review.

<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="media/f-parts.en.dark.png"><img src="media/f-parts.en.png" width="330" alt="Settings in the app: the table of Pult's parts — the computer, the app and the relay on the server, this phone, the VS Code tabs, the hooks, Claude Code, the release — each with what it runs and whether it is as in main; the switch that checks new Claude Code versions"></picture></p>

And:

- **Voice** — a voice message in the topic, or the microphone in the app, arrives as text (Groq Whisper, with a key of yours).
- **Model and effort** — per session, switched while it runs; a default for the sessions Pult starts. The models carry
  their versions as the session's Claude Code names them ("Fable 5.2", "Opus 5.5"), older ones under Other versions.
- **Ticks** on your message — sent, read by the agent — and a pager that knows whether you're at the computer.
- **The battery** — on a laptop, Home shows its charge, and Pult writes when it runs low, before the machine sleeps.
- **Pinned and hidden projects** — a slide along the row.
- **`pult run`** for your own long commands, reported like a turn.

**[All of it](guide/usage.md)**.

## Where it's going

The next steps of the universal remote, one release each:

- **Spend by vendor** — Resources shows what each vendor took: Codex's windows, the dollars of each key, beside your
  Claude plan's limits.
- **Hand a task over** — midway, to another vendor: what you asked, what is done, the changes and what is left.

## Next to the official options

Anthropic has its own ways to reach Claude Code away from the keyboard. If they fit you, use them.

| | Pult | [Remote Control](https://code.claude.com/docs/en/remote-control) | [Channels](https://code.claude.com/docs/en/channels) |
|---|---|---|---|
| Where you answer | an app inside Telegram, and the chat | claude.ai/code or the Claude app | Telegram, Discord or iMessage |
| Which sessions | every VS Code tab and terminal session, picked up by hooks | the ones you connect, or all with its auto-connect setting | a session started with `claude --channels …` |
| Other vendors | DeepSeek, GLM or Kimi inside Claude Code, or a model of your own through Ollama; Codex reviews the work | — | — |
| Your sign-in | whatever Claude Code is signed in with | a claude.ai plan; API keys aren't supported | claude.ai or a Console API key |
| Status | independent, open source | official | official, research preview |

## Safe by default

Only your Telegram account, only in your group. No port opened on your computer. The optional relay keeps nothing on
disk, but whoever controls its server can act in Pult as you: put it on a server you trust as much as your computer.
No telemetry.
A project's code goes to another vendor only as that project's model, which you pick, or for a review you tap and
allow; a vendor's session never starts without your key. Pult drives the agents already signed in on your computer, with your plans — read their terms and
decide for yourself. **[Security, privacy and your plans](guide/usage.md#security-and-privacy)** · [SECURITY.md](SECURITY.md)

Pult is an independent open-source project, not affiliated with or endorsed by Anthropic, OpenAI or any other vendor
it works with. Claude and Claude Code are trademarks of Anthropic, Codex and ChatGPT of OpenAI; other names belong to
their owners.

---

[Install](guide/install.md) · [Using it](guide/usage.md) · [Troubleshooting](guide/troubleshooting.md) ·
[Architecture](ARCHITECTURE.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [MIT](LICENSE)
