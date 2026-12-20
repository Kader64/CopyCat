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

While the bot answers it does not listen. A slow reply plays a short “thinking” sound first. Cut a reply short with `!stop`: it is not remembered, only that you interrupted.

Ask for things naturally: *“Eve, mute Johnny”*, *“write us your story in #general”*, *“you are bad today, leave”*. The character may agree, refuse, tease or bargain, and you may try to talk it round.

## Commands

Text commands, the same for every character. Who may use what is in [`config/commands.yaml`](config/commands.yaml).

| Command | Does | Default access |
|---|---|---|
| `!join` (`!come`) | join your voice channel | anyone |
| `!leave` (`!disconnect`, `!bye`) | leave | anyone |
| `!stop` | interrupt the current reply and pending actions | anyone |
| `!clone "name"` (`!copy`) | switch character on every server | owner |
| `!clone list` | list characters | owner |
| `!stats` | state of the bot | anyone |
| `!clear` | wipe the active character's memory **on this server** | owner |

### Actions of the character

The character is a person: it acts **by its own decision**, whether someone asked or it simply felt like it (muting someone who keeps talking over everybody, creating a channel for a topic, ...). People cannot trigger actions, they can only ask. The actions are the `actions:` section of [`config/commands.yaml`](config/commands.yaml):

| Group | Actions |
|---|---|
| people in voice | `mute`, `unmute`, `deafen`, `undeafen`, `kick` (out of voice), `move` (to another voice channel; never into one the person cannot see or join) |
| writing | `message` (post in a text channel), `dm`, `read_history` (read the latest messages of a channel) |
| channels | `create_text`, `create_voice`, `create_category`; `rename_channel`, `set_topic`, `set_limit`, `delete_channel`, `clear_messages` (the last five work **only on channels the bot created itself**) |
| itself | `join` (move to another voice channel), `leave` |

How it works: the model writes tags inside its reply (`Out you go. [KICK John] Next!`). Tags are never spoken; each one fires exactly when playback reaches that point. Several tags run one after another; a failing one never stops the rest, and the bot stays in character instead of reporting errors (it only remembers what did not happen). `join` and `leave` always run after it has finished speaking. `read_history` is the exception: the model stops there, the channel is read, and the model continues its reply knowing the messages (one more LLM call per reading).

**Permissions, two gates.**
1. *Gate 1 (always on):* the model is told which actions the speaker normally has the permission for and which not, and which channels the speaker cannot see. It decides by itself: it may refuse a request, or do something anyway on its own initiative.
2. *Gate 2 (optional, `commands.enforce_speaker_permissions`, default **off**):* also refuse at execution time when the speaker lacks the permission. The refusal is logged and remembered, never spoken. With the default off, the character's decision is final: with the Administrator permission it can mute, kick, create or read channels even when the person who talked to it could not.

Rules that always apply, whatever the gates: the bot renames, deletes and cleans **only channels it created** (tracked in `data/owned_channels.json`), and a person is never moved into a channel they cannot see or join. Text commands (`!clone`, `!clear`, ...) are issued by people and always check their permissions.

**Limits against spam** (`commands:` in `config/config.yaml`): `max_actions_per_reply` (5), `max_created_channels` (10 per server), `max_clear_messages` (50), `history_max_messages` (20), `history_reads_per_reply` (2).

## Characters

`characters/<id>/` (folder name = id, lowercase):

| File | |
|---|---|
| `character.yaml` | name, description, wake words, language, voice sample + transcript, optional fillers |
| `persona.md` | who the character is (the shared speaking rules and the actions come from the code) |
| `reference.wav` | 5-15 s of one speaker, no music |

Adding a character: create the folder with these files and restart the bot. Everything else is generated into `data/`; `characters/` holds only what you write.

While a character is active, the bot's **status** shows its name (*Listening to “Evelynn”*), so everybody knows who it is mimicking. The bot never changes its own name or picture (Discord limits how often that is allowed). `description` is shown in `!clone list` and tells the model who it is.

### Loading pipeline (at startup, per character, with a log line for each step)

1. **files**: `character.yaml`, persona and voice sample are validated.
2. **voice**: a TTS profile is written to `data/tts_profiles/<id>/` and a test synthesis proves it works. If full cloning fails it retries in speaker-only mode; if that fails too the character is marked unavailable and the bot keeps the previous one.
3. **fillers**: a few short “thinking” sounds are rendered in the character's voice.
4. **replies**: the chat lines for the text commands (`!join`, `!stop`, ...), always written by the LLM from the persona and regenerated when the persona, name, description or language change. Text only: nothing is voiced in advance except the fillers. To edit them by hand, set `"locked": true` in `data/characters/<id>/replies.json`: a locked file is never regenerated or overwritten (situations you delete fall back to neutral defaults).

Results are cached in `data/characters/<id>/`: the voice part depends only on the sample, transcript and TTS settings, the chat lines only on the persona. Switching characters deletes nothing. `!clone` is instant: the bot shows *cloning...* (busy), stops listening for a moment, then everything (voice, persona, wake words, replies and the status) follows the new character.

## Memory

One file per server and character: `data/memory/<server id>/<character id>.json`, the last 15 exchanges (`ai.conversation_turns`). Servers never share memory, so nothing said on one server can come up on another. It also records what the character did, what failed, and who interrupted it.

## Configuration

All in [`config/`](config/): `config.yaml` (commented), `commands.yaml`, `people.yaml`. Any value can be overridden by an environment variable or `.env` as `SECTION_KEY`, e.g. `STT_MODEL=small`, `LIMITS_MAX_VOICE_SESSIONS=1`. Notable:

- `limits.max_voice_sessions`: voice sessions at once over **all** servers (default 1, `-1` = no limit). While one is active the bot cannot join another server.
- `characters.filler_after_ms`: delay before the “thinking” sound (0 = off).
- `discord.require_admin`: refuse `!join` where the bot is not Administrator.
- `commands.enforce_speaker_permissions`: gate 2 of the permission model (default `false`, see above).
- `commands.max_actions_per_reply`, `max_created_channels`, `max_clear_messages`, `history_max_messages`, `history_reads_per_reply`: limits for the bot.

## Changing the TTS model

The bot only talks HTTP to the `tts` container (`POST /v1/audio/speech`, streamed 16-bit mono PCM, voice = `clone:<character id>`). The backend is a folder in `tts/`: set `TTS_BACKEND=<folder>` in `.env`, adjust `TTS_URL` / `TTS_MODEL` / `TTS_SAMPLE_RATE` if needed, rebuild. A backend must listen on port 8880 and read voice profiles from `/voices/profiles`. The default (`tts/qwen3`) runs [Qwen3-TTS-Openai-Fastapi](https://github.com/groxaxo/Qwen3-TTS-Openai-Fastapi); profiles are looked up on every request, so the TTS container needs no restart for new characters.

## Project layout

```
config/        config.yaml  commands.yaml  people.yaml
characters/    <id>/ character.yaml  persona.md  reference.wav      (only what you write)
data/          memory/<server>/<id>.json  state.json  owned_channels.json  characters/<id>/ (cache)  tts_profiles/<id>/
copycat/
  bot.py main.py config.py   wiring, entry point, settings
  characters/                models, loading pipeline (builder), active character (manager)
  brain/                     llm, prompt, memory, replier, tags (inline action tags), reply_state
  commands/                  specs, registry, executor, handlers, runner, text commands, actions prompt
  voice/                     session, pipeline, receiver, playback (with cue points), manager, dave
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
- **Slow replies**: watch the `TTS ... RTF` log lines; above 1.0 the TTS is slower than speech. A shorter reference sample and the settings in `tts/qwen3/config.yaml` help.
- **Silent / choppy audio**: check `!stats` footer (`opus ok`, `DAVE ...`), raise `audio.speech_prebuffer_ms`.
- **Nothing happens after the wake word**: `docker compose logs -f copycat`; the `STT` and `Wake word` lines show what was heard.
