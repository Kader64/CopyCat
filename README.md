# CopyCat

A Discord voice bot that lives in your voice channel as a **character** (default: CopyCat). It listens, answers out loud in the character's cloned voice when it hears its name, and can *act* on the server while it talks. The character is a person, not a tool: you ask, it decides.

If you need a moderator bot, check out [EveBot](https://github.com/Kader64/EveBot).

Everything about a character (persona, voice, wake words, description) lives in its own folder, separate from the code.

## Requirements

- Docker with an NVIDIA GPU (Whisper and the TTS model run on it; 8 GB VRAM is enough)
- A Discord bot token with the **Message Content**, **Server Members** and **Voice States** intents.
- An [NVIDIA NIM](https://build.nvidia.com) API key for the LLM
- The bot needs the **Administrator** permission on every server it joins (`discord.require_admin`, default on); with it no action can fail for a missing permission.

## Quick start

1. Copy `.env.example` to `.env`, set `DISCORD_TOKEN` and `AI_NIM_API_KEY`.
2. Optional: copy `config/people.example.yaml` to `config/people.yaml` (spoken nicknames of your friends).
3. Add the voice sample of the default character: `characters/copycat/reference.wav` plus its exact words in `characters/copycat/character.yaml` (`voice.transcript`). Until then CopyCat is *unavailable* and the bot falls back to another character (the log says why). See [Characters](#characters).
4. `docker compose up --build -d`, then `docker compose logs -f copycat`. The first start downloads Whisper (~1.6 GB) and the TTS model.
5. Join a voice channel and type `!join`. Say *“CopyCat, tell me a joke”*.

Restarts are manual: `docker compose restart copycat`.

## Talking to the bot

| You say | What happens |
|---|---|
| “Hey CopyCat, tell me a joke” | Activation sound, the whole sentence is the request |
| “CopyCat” (alone) | Activation sound, your next sentence is the request (6 s window) |
| anything without the wake word | ignored |

While the bot answers it does not listen. Cut a reply short with `!stop`: it is not remembered, only that you interrupted.

Ask for things naturally: *“CopyCat, mute Johnny”*, *“write us your story in #general”*, *“you are bad today, leave”*. The character may agree, refuse, tease or bargain, and you may try to talk it round.

## Commands

Text commands, the same for every character. Who may use what is in [`config/commands.yaml`](config/commands.yaml).

| Command | Does | Default access |
|---|---|---|
| `!join` (`!come`) | join your voice channel | anyone |
| `!leave` (`!disconnect`, `!bye`) | leave | anyone |
| `!stop` | interrupt the current reply and pending actions | anyone |
| `!clone "name"` (`!copy`) | switch character on every server | owner |
| `!clone list` | list characters | owner |
| `!model 2` / `!model qwen` | switch the LLM on every server (`!model list` shows them) | owner |
| `!record @person [seconds]` (`!sample`) | record a person and transcribe it, `!record stop` ends it, see [Recordings](#recordings) | owner |
| `!stats` | state of the bot | anyone |
| `!clear` | wipe the active character's memory **on this server** | owner |

### Actions of the character

The character is a person: it acts **by its own decision**, whether someone asked or it simply felt like it (muting someone who keeps talking over everybody, creating a channel for a topic, ...). People cannot trigger actions, they can only ask. The actions are the `actions:` section of [`config/commands.yaml`](config/commands.yaml):

| Group | Actions |
|---|---|
| people in voice | `mute`, `unmute`, `deafen`, `undeafen`, `kick` (out of voice), `move` (to another voice channel; never into one the person cannot see or join). They work on **anybody on the server who is in some voice channel**, not only in the bot's channel; the model is told who is where |
| writing | `message` (post in a text channel), `dm`, `read_history` (read the latest messages of a channel) |
| channels | `create_text`, `create_voice`, `create_category`; `rename_channel`, `set_topic`, `set_limit`, `delete_channel`, `clear_messages` (the last five work **only on channels the bot created itself**) |
| timing | `wait` (holds back the actions after it for some seconds, e.g. mute, wait 10, unmute; the speech is not delayed) |
| itself | `join` (move to another voice channel), `leave` |

**Permissions, two gates.**
1. *Gate 1 (always on):* the model is told which actions the speaker normally has the permission for and which not, and which channels the speaker cannot see. It decides by itself: it may refuse a request, or do something anyway on its own initiative.
2. *Gate 2 (optional, `commands.enforce_speaker_permissions`, default **off**):* also refuse at execution time when the speaker lacks the permission. The refusal is logged and remembered, never spoken. With the default off, the character's decision is final: with the Administrator permission it can mute, kick, create or read channels even when the person who talked to it could not.

Rules that always apply, whatever the gates: the bot renames, deletes and cleans **only channels it created** (tracked in `data/owned_channels.json`), and a person is never moved into a channel they cannot see or join. Text commands (`!clone`, `!clear`, ...) are issued by people and always check their permissions.

**Limits against spam** (`commands:` in `config/config.yaml`): `max_actions_per_reply` (30), `max_created_channels` (10 per server), `max_clear_messages` (50), `history_max_messages` (20), `history_reads_per_reply` (2), `max_wait_s` (15). The model is told all of these limits, and who is where, with every request.

## Characters

`characters/<id>/` (folder name = id, lowercase):

| File | |
|---|---|
| `character.yaml` | name, description, wake words, language, voice sample + transcript |
| `persona.md` | who the character is (the shared speaking rules and the actions come from the code) |
| `reference.wav` | 5-15 s of one speaker, no music |

Adding a character: create the folder with these files and restart the bot. Everything else is generated into `data/`; `characters/` holds only what you write.

While a character is active, the bot's **status** shows its name (*Listening to “CopyCat”*), so everybody knows who it is mimicking. The bot never changes its own name or picture (Discord limits how often that is allowed). `description` is shown in `!clone list` and tells the model who it is.

### Loading pipeline (at startup, per character, with a log line for each step)

1. **files**: `character.yaml`, persona and voice sample are validated.
2. **voice**: a TTS profile is written to `data/tts_profiles/<id>/` and a test synthesis proves it works. If full cloning fails it retries in speaker-only mode; if that fails too the character is marked unavailable and the bot keeps the previous one.
3. **replies**: the chat lines for the text commands (`!join`, `!stop`, ...), always written by the LLM from the persona and regenerated when the persona, name, description or language change. Text only: nothing is voiced in advance. To edit them by hand, set `"locked": true` in `data/characters/<id>/replies.json`: a locked file is never regenerated or overwritten (situations you delete fall back to neutral defaults).

Results are cached in `data/characters/<id>/`: the voice part depends only on the sample, transcript and TTS settings, the chat lines only on the persona. Switching characters deletes nothing. `!clone` is instant: the bot shows *cloning...* (busy), stops listening for a moment, then everything (voice, persona, wake words, replies and the status) follows the new character.

## Recordings

`!record @Sam 20` records up to 20 seconds of Sam's speech (default and maximum: `record.max_s`, 30). The bot must be in the same voice channel. Pauses neither end the recording nor count; the parts are joined into one file. It ends when the length is reached, with `!record stop`, when the person or the bot leaves, or after `record.max_wait_s` (300 s). `!stop` only silences the bot. When 3 seconds of speech are left (`record.warn_s`), the chat says so, so that the sentence can be finished; recordings shorter than twice that get no warning.

The result is `records/<person>/<person>_<date>_<time>.wav` (48 kHz mono) and a `.txt` with the transcript in the language that was spoken. The start, the end (before the file is saved), the transcript and any error are posted in the chat. Record only people who agreed to it.

## Memory

One file per server and character: `data/memory/<server id>/<character id>.json`, the last 15 exchanges (`ai.conversation_turns`). Servers never share memory, so nothing said on one server can come up on another. It also knows how long the breaks between conversations were (from 10 minutes on), and records what the character did, what failed, and who interrupted it.

## Configuration

All in [`config/`](config/): `config.yaml` (commented), `commands.yaml`, `people.yaml`. Any value can be overridden by an environment variable or `.env` as `SECTION_KEY`, e.g. `STT_MODEL=small`, `LIMITS_MAX_VOICE_SESSIONS=1`. Notable:

- `limits.max_voice_sessions`: voice sessions at once over **all** servers (default 1, `-1` = no limit). While one is active the bot cannot join another server.
- `discord.require_admin`: refuse `!join` where the bot is not Administrator.
- `commands.enforce_speaker_permissions`: gate 2 of the permission model (default `false`, see above).
- `ai.extra_body` / `ai.model_extra_body`: extra request fields per model (reasoning switch), see *Choosing the LLM*.
- `commands.max_actions_per_reply`, `max_created_channels`, `max_clear_messages`, `history_max_messages`, `history_reads_per_reply`, `max_wait_s`: limits for the bot.

## Choosing the LLM

Replies are produced by NVIDIA NIM models: `ai.primary_model` and `ai.fallback_models`, listed in your order of preference. For a live voice conversation **hidden reasoning is switched off** by default (`ai.extra_body: {chat_template_kwargs: {enable_thinking: false}}`): it only adds seconds of silence and can use up `max_tokens` before the first visible word, which gives empty or cut-off replies. The trade-off is that small reasoning models are less precise without it (for example at writing action tags). What helps:

- Prefer a good **non-reasoning instruct** model as `primary_model`; keep reasoning models as fallbacks.
- Let one model think anyway: `ai.model_extra_body: {"some/model": {chat_template_kwargs: {enable_thinking: true}}}` and raise `ai.max_tokens` (4096). Expect slower replies.
- A model that rejects an extra field is detected on the first 400/422 and the field is dropped for it automatically.
- The log warns when a reply was **cut off at `max_tokens`** and how much of it was hidden reasoning. A tag cut off mid-way is dropped, never spoken or executed.

### Selected model and fallback

- **At startup** `ai.primary_model` is checked. Only if it does not answer, the next one is tried. The first that works is selected.
- **The selected model stays selected** while it works. If it fails during a request, the next one answers and becomes the selected one. The bot never goes back by itself.
- **If the connection breaks mid-answer**, the rest is asked for from the next model, so the sentence is finished. The selected model does not change.
- **`!model list`** shows the models, **`!model 2`** or **`!model qwen`** selects one (bot owner). The model is checked first; if it does not answer, the current one stays. A restart begins with `ai.primary_model` again.

## Logs

One format for everything the bot process writes (`copycat/logs.py`); the TTS container has its own.

```
2026-12-22 14:03:11.482 INFO    brain.llm: Model check ok | model=qwen/qwen4-35b-a3b latency_ms=412 thinking=no
```

## Changing the TTS model

The bot only talks HTTP to the `tts` container (`POST /v1/audio/speech`, streamed 16-bit mono PCM, voice = `clone:<character id>`). The backend is a folder in `tts/`: set `TTS_BACKEND=<folder>` in `.env`, adjust `TTS_URL` / `TTS_MODEL` / `TTS_SAMPLE_RATE` if needed, rebuild. A backend must listen on port 8880 and read voice profiles from `/voices/profiles`. The default (`tts/qwen3`) runs [Qwen3-TTS-Openai-Fastapi](https://github.com/groxaxo/Qwen3-TTS-Openai-Fastapi); profiles are looked up on every request, so the TTS container needs no restart for new characters.

## Project layout

```
config/        config.yaml  commands.yaml  people.yaml
characters/    <id>/ character.yaml  persona.md  reference.wav      (only what you write)
records/       <person>/ .wav + .txt made with !record
data/          memory/<server>/<id>.json  state.json  owned_channels.json  characters/<id>/ (cache)  tts_profiles/<id>/
copycat/
  bot.py main.py config.py   wiring, entry point, settings
  logs.py                    the log format
  characters/                models, loading pipeline (builder), active character (manager)
  brain/                     llm, prompt, memory, replier, tags (inline action tags), reply_state
  commands/                  specs, registry, executor, handlers, runner, text commands, actions prompt
  voice/                     session, pipeline, receiver, playback (with cue points), recorder, manager, dave
  speech/                    vad, stt, tts, wake word, audio helpers
tts/           TTS server images
```

New handler (a new kind of action or command): one small class with `@register_handler` in `copycat/commands/handlers/`, then an entry in `commands.yaml`. Variants of existing handlers (e.g. another voice-state change) need no Python.

## Docker cheat sheet

```
docker compose up --build -d          start / rebuild
docker compose logs -f copycat        bot logs (the character loading pipeline is at the top)
docker compose logs -f tts            TTS logs
docker compose restart copycat        restart the bot (after changing code, config/ or characters/)
docker compose down                   stop
docker compose down -v                stop and delete downloaded models (memory and characters stay)
```

## Troubleshooting

- **“Administrator” refusal on `!join`**: grant the bot Administrator, or set `discord.require_admin: false`.
- **A character is “unavailable”**: the log says which pipeline step failed (usually the transcript does not match the sample, or the TTS container is not ready).
- **Slow replies**: watch `rtf=` in the `TTS done` log lines; above 1.0 the TTS is slower than speech. A shorter reference sample and the settings in `tts/qwen3/config.yaml` help.
- **The voice stops or stutters in the middle of a reply**, look at the log of that reply:
  - `Reply broke off` / `Reply stays cut off`: the LLM connection broke.
  - `Reply cut off at max_tokens`: raise `ai.max_tokens`.
  - `Speech had pauses`: audio was not ready in time. If `TTS done` shows `rtf` near or above 1, the TTS is too slow for the GPU.
  - `TTS failed`: a sentence was skipped, see `docker compose logs tts`.
- **Silent / choppy audio**: check `!stats` footer (`opus ok`, `DAVE ...`), raise `audio.speech_prebuffer_ms`.
- **Nothing happens after the wake word**: `docker compose logs -f copycat`; the `STT done` and `Wake word heard` lines show what was heard.