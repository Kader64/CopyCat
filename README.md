# CopyCat

A Discord voice bot that lives in your voice channel as a **character** (default: CopyCat). It listens, answers out loud in the character's cloned voice when it hears its name, and can *act* on the server while it talks. The character is a person, not a tool: you ask, **it** decides.

If you need a moderator bot, check out [EveBot](https://github.com/Kader64/EveBot).

Everything about a character (persona, voice, wake words, description) lives in its own folder, separate from the code. One bot instance = one active character for all servers.

## Requirements

- Docker with an NVIDIA GPU (Whisper and the TTS model run on it; 8 GB VRAM is enough)
- A Discord bot token with the **Message Content**, **Server Members** and **Voice States** intents. Turn **Public Bot** off in the Developer Portal so only you can invite it.
- An [NVIDIA NIM](https://build.nvidia.com) API key for the LLM
- The bot needs the **Administrator** permission on every server it joins (`discord.require_admin`, default on); with it no action can fail for a missing permission.

## Quick start

1. Copy `.env.example` to `.env`, set `DISCORD_TOKEN` and `AI_NIM_API_KEY`.
2. Optional: copy `config/people.example.yaml` to `config/people.yaml` (spoken nicknames of your friends).
3. Add the voice sample of the default character: `characters/copycat/reference.wav` plus its exact words in `characters/copycat/character.yaml` (`voice.transcript`). See [Characters](#characters).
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
| `!clear` | wipe the active character's memory | owner |

### Actions of the character

While speaking, the character can trigger: `mute`, `unmute`, `deafen`, `undeafen`, `kick` (out of voice), `move`, `message` (post in a text channel), `dm`, `join` (move itself), `leave`. They are the `actions:` section of `commands.yaml`, each with the Discord permissions the **person asking** must have (`permissions: []` = anyone may ask; e.g. set `speaker_channel_check: false` to let anyone make it post in any channel).

How it works: the model writes tags inside its reply (`Out you go. [KICK John] Next!`). Tags are never spoken; each one fires exactly when playback reaches that point. Several tags run one after another; a failing one never stops the rest, and the bot stays in character instead of reporting errors (it only remembers what did not happen). `join` and `leave` always run after it has finished speaking. The model is told what the speaker may ask for, the code checks again before executing.

## Characters

`characters/<id>/` (folder name = id, lowercase):

| File | |
|---|---|
| `character.yaml` | name, description, wake words, language, voice sample + transcript, optional fillers |
| `persona.md` | who the character is (the shared speaking rules and the actions come from the code) |
| `reference.wav` | 5-15 s of one speaker, no music |

Adding a character: create the folder with these files and restart the bot. Everything else is generated into `data/`; `characters/` holds only what you write.

While a character is active, the bot's **nickname and "About me" on every server** are its name and `description`. They are changed on every `!clone`: the server profile has no hourly limit, unlike the global username. The profile picture is never changed by the bot.

### Loading pipeline (at startup, per character, with a log line for each step)

1. **files**: `character.yaml`, persona and voice sample are validated.
2. **voice**: a TTS profile is written to `data/tts_profiles/<id>/` and a test synthesis proves it works. If full cloning fails it retries in speaker-only mode; if that fails too the character is marked unavailable and the bot keeps the previous one.
3. **fillers**: a few short “thinking” sounds are rendered in the character's voice.
4. **replies**: the chat lines for the text commands (`!join`, `!stop`, ...), always written by the LLM from the persona and regenerated when the persona, name, description or language change. Text only: nothing is voiced in advance except the fillers. To edit them by hand, set `"locked": true` in `data/characters/<id>/replies.json`: a locked file is never regenerated or overwritten (situations you delete fall back to neutral defaults).

Results are cached in `data/characters/<id>/`: the voice part depends only on the sample, transcript and TTS settings, the chat lines only on the persona. Switching characters deletes nothing. `!clone` is instant: the bot shows *cloning...* (busy), stops listening for a moment, then everything (voice, persona, wake words, memory, replies, nickname and "About me") follows the new character.

## Memory

One file per character, shared by all servers: `data/memory/<id>.json`, the last 15 exchanges (`ai.conversation_turns`). It also records what the character did, what failed, and who interrupted it.

## Configuration

All in [`config/`](config/): `config.yaml` (commented), `commands.yaml`, `people.yaml`. Any value can be overridden by an environment variable or `.env` as `SECTION_KEY`, e.g. `STT_MODEL=small`, `LIMITS_MAX_VOICE_SESSIONS=1`. Notable:

- `limits.max_voice_sessions`: voice sessions at once over **all** servers (default 1, `-1` = no limit). While one is active the bot cannot join another server.
- `characters.filler_after_ms`: delay before the “thinking” sound (0 = off).
- `discord.require_admin`: refuse `!join` where the bot is not Administrator.

## Changing the TTS model

The bot only talks HTTP to the `tts` container (`POST /v1/audio/speech`, streamed 16-bit mono PCM, voice = `clone:<character id>`). The backend is a folder in `tts/`: set `TTS_BACKEND=<folder>` in `.env`, adjust `TTS_URL` / `TTS_MODEL` / `TTS_SAMPLE_RATE` if needed, rebuild. A backend must listen on port 8880 and read voice profiles from `/voices/profiles`. The default (`tts/qwen3`) runs [Qwen3-TTS-Openai-Fastapi](https://github.com/groxaxo/Qwen3-TTS-Openai-Fastapi); profiles are looked up on every request, so the TTS container needs no restart for new characters.

## Project layout

```
config/        config.yaml  commands.yaml  people.yaml
characters/    <id>/ character.yaml  persona.md  reference.wav      (only what you write)
data/          memory/<id>.json  state.json  characters/<id>/ (cache)  tts_profiles/<id>/   (only what the bot writes)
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
