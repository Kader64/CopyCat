# CopyCat

A Discord voice bot that lives in your voice channel as a **character**. It answers out loud in a cloned voice when it hears its name, and can act on the server while it talks. The character is a person, not a tool: you ask, it decides.

Looking for a moderation bot? See [EveBot](https://github.com/Kader64/EveBot).

**How it works:** Silero VAD → faster-whisper → wake word → LLM (NVIDIA NIM) → Qwen3-TTS → Discord. Speech recognition and synthesis run on your GPU; the text of a request, the recent conversation and the names of members and channels are sent to NVIDIA NIM.

## Requirements

- Docker and an NVIDIA GPU (8 GB VRAM is enough)
- A Discord bot token with the **Message Content** and **Server Members** intents enabled in the Developer Portal
- The **Administrator** permission for the bot (or set `discord.require_admin: false`)
- An [NVIDIA NIM](https://build.nvidia.com) API key

## Quick start

1. Copy `.env.example` to `.env` and set `DISCORD_TOKEN` and `AI_NIM_API_KEY`.
2. Optional: copy `config/people.example.yaml` to `config/people.yaml` and add the spoken nicknames of your friends.
3. Run `docker compose up --build -d`. The first start downloads the models; follow it with `docker compose logs -f copycat`.
4. Join a voice channel, type `!join` and say *“CopyCat, tell me a joke”*.

You can say the wake word together with the request, or alone and then speak after the activation sound. While the bot answers it does not listen; `!stop` cuts it short.

## Commands

| Command | Does | Access |
|---|---|---|
| `!join` / `!leave` | join your voice channel / leave it | anyone |
| `!stop` | interrupt the reply and cancel pending actions | anyone |
| `!stats` | state of the bot | anyone |
| `!clone "name"`, `!clone list` | switch character (on every server), list them | owner |
| `!model 2`, `!model qwen`, `!model list` | switch the LLM (on every server), list them | owner |
| `!record @person [seconds]`, `!record stop` | save a voice sample and its transcript to `records/` | owner |
| `!clear` | wipe the active character's memory on this server | owner |

Record only people who agreed to it. Aliases and access rights are set in [`config/commands.yaml`](config/commands.yaml).

## Actions

People cannot trigger actions, they can only ask; the character may agree, refuse, or act on its own initiative.

| Group | Actions |
|---|---|
| People in voice | `mute`, `unmute`, `deafen`, `undeafen`, `kick`, `move` |
| Writing | `message`, `dm`, `read_history` |
| Channels | `create_text`, `create_voice`, `create_category`; only on channels it created: `rename_channel`, `set_topic`, `set_limit`, `delete_channel`, `clear_messages` |
| Itself and timing | `join`, `leave`, `wait` |

> **Permissions:** by default the character is only *told* what the speaker may ask for, and its own decision is final. It can therefore mute or kick someone for a person who has no right to do that. Set `commands.enforce_speaker_permissions: true` to refuse such actions.

`commands.protected_user_ids` lists people who can never be a target, and `commands.actions_enabled: false` turns all actions off.

## Characters

Each character is a folder `characters/<id>/` (lowercase name):

| File | Content |
|---|---|
| `character.yaml` | name, description, language, wake words, transcript of the voice sample |
| `persona.md` | who the character is |
| `reference.wav` | voice sample: 5-15 s, one speaker, no music |

Add the folder and restart the bot. Everything generated goes to `data/`. To write the chat lines of a character yourself, set `"locked": true` in `data/characters/<id>/replies.json`.

Memory is separate for every server and character and holds the last 15 exchanges (`ai.conversation_turns`).

## Configuration

Settings are in [`config/config.yaml`](config/config.yaml), with comments. Any of them can be overridden in `.env` as `SECTION_KEY`, e.g. `STT_MODEL=small` (the `logging` section uses `LOG_`, e.g. `LOG_LEVEL=DEBUG`).

- **Voice sessions:** `limits.max_voice_sessions` counts all servers together (default 1, `-1` = no limit).
- **LLM:** the first working model of `ai.primary_model` and `ai.fallback_models` is used, and the next one takes over when it fails. Prefer a non-reasoning instruct model: hidden reasoning is off by default because it delays speech. `ai.model_extra_body` turns it on for one model; then raise `ai.max_tokens`, e.g. to 4096.
- **TTS:** `TTS_BACKEND` in `.env` selects a folder in `tts/`. A backend serves `POST /v1/audio/speech` (streamed 16-bit mono PCM) and `GET /health` on port 8880, and reads voice profiles from `/voices/profiles`. The default runs [Qwen3-TTS-Openai-Fastapi](https://github.com/groxaxo/Qwen3-TTS-Openai-Fastapi).

## Development

```
copycat/
  brain/        LLM client, prompt, memory, replies, action tags
  characters/   loading pipeline and the active character
  commands/     text commands, actions and their handlers
  speech/       VAD, speech recognition, TTS client, wake word
  voice/        voice session, receiving, playback, recording
config/  characters/  tts/        what you edit
data/    records/                 what the bot writes
```

A new command or action is a class with `@register_handler` in `copycat/commands/handlers/` plus an entry in `commands.yaml`.

```
docker compose restart copycat    after changing code, config/ or characters/
docker compose up --build -d      after changing dependencies, .env or tts/
docker compose down               stop (add -v to delete the downloaded models too)
```

## Troubleshooting

| Problem | What to check |
|---|---|
| A character is unavailable | The log names the failed step; usually the transcript does not match the sample, or the TTS server is not ready |
| No reaction to the wake word | `STT done` and `Wake word heard` in the log show what was understood |
| Slow or stuttering speech | `rtf` above 1 in `TTS done` means the GPU is too slow: use a shorter sample, tune `tts/qwen3/config.yaml` or raise `audio.speech_prebuffer_ms` |
| Replies are cut off | `Reply cut off at max_tokens`: raise `ai.max_tokens`; `Reply broke off`: the LLM connection failed |
| The bot is silent | `!stats` (opus and DAVE state) and `docker compose logs tts` |
