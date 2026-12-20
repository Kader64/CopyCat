"""The character loading pipeline. For every folder in ``characters/`` it runs these steps and logs each one:

  1. files     character.yaml, persona and voice sample exist and make sense
  2. voice     TTS voice profile written to ``data/tts_profiles/<id>/``; a test synthesis proves it works.
               If a full clone fails, it is retried in the speaker-only mode; if that fails too the
               character is unavailable (and the bot keeps the previous one).
  3. fillers   short "thinking" sounds rendered with the character's voice
  4. replies   chat lines for the text commands: yours from character.yaml, the rest written by the LLM
  5. avatar    image checked (applied to the bot account when the character becomes active)

Results are cached in ``characters/<id>/generated/``. The voice cache depends only on the voice sample,
its transcript and the TTS settings; the replies cache only on the persona. Changing one never redoes
the other, and switching characters never deletes anything.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import wave
from pathlib import Path

import numpy as np
import yaml
from pydantic import ValidationError

from copycat.brain.llm import ChatMessage, NIMClient
from copycat.brain.text import strip_think
from copycat.characters.models import ID_RE, LANGUAGE_NAMES, Character, CharacterSpec, valid_template
from copycat.characters.replies import REPLY_KEYS
from copycat.config import CharactersConfig, TTSConfig
from copycat.speech.audio import decode_wav, trim_silence, write_wav
from copycat.speech.tts import TTSClient, TTSError

log = logging.getLogger(__name__)

PROBE_TEXT = "Mm. Testing, one two three."
_MAX_AVATAR_BYTES = 8 * 1024 * 1024


class CharacterError(Exception):
    """A character cannot be used; the message says why."""


def _sha(*parts: object) -> str:
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:16]


def _write_atomic(path: Path, data: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
    os.replace(tmp, path)


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _is_image(data: bytes) -> bool:
    return data[:4] == b"\x89PNG" or data[:2] == b"\xff\xd8" or data[:4] == b"GIF8" or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")


class CharacterBuilder:
    def __init__(self, cfg: CharactersConfig, tts_cfg: TTSConfig, tts: TTSClient, llm: NIMClient, profiles_dir: Path):
        self.cfg, self.tts_cfg, self.tts, self.llm = cfg, tts_cfg, tts, llm
        self.profiles_dir = Path(profiles_dir)

    async def build_all(self) -> tuple[dict[str, Character], dict[str, str]]:
        """Build every character; one that fails is reported and left out, it never stops the others."""
        root = Path(self.cfg.dir)
        folders = sorted(p for p in root.iterdir() if (p / "character.yaml").is_file()) if root.is_dir() else []
        if not folders:
            log.error("No characters found in %s (expected <id>/character.yaml)", root.resolve())
        log.info("Loading %d character(s): %s", len(folders), ", ".join(p.name for p in folders))
        built: dict[str, Character] = {}
        failed: dict[str, str] = {}
        for folder in folders:
            try:
                built[folder.name] = await self.build(folder)
            except CharacterError as e:
                failed[folder.name] = str(e)
                log.error("[%s] unavailable: %s", folder.name, e)
            except Exception as e:  # noqa: BLE001 - one broken character must not stop the bot
                failed[folder.name] = f"{type(e).__name__}: {e}"
                log.exception("[%s] unexpected error while loading", folder.name)
        return built, failed

    async def build(self, folder: Path) -> Character:
        cid = folder.name
        generated = folder / "generated"
        spec, persona, wake_words, ref = self._step_files(folder)
        voice_id, voice_hash, degraded = await self._step_voice(cid, spec, ref, generated)
        fillers = await self._step_fillers(cid, spec, voice_id, f"{voice_hash}|{int(degraded or spec.voice.speaker_only)}", generated)
        replies = await self._step_replies(cid, spec, persona, generated)
        avatar, avatar_hash = self._step_avatar(cid, spec, folder)
        _write_atomic(generated / "build.json", json.dumps({"voice_hash": voice_hash, "speaker_only_fallback": degraded}))
        log.info("[%s] ready: voice %s%s, %d filler(s), %d reply set(s), avatar %s", cid, voice_id,
                 " (speaker-only)" if degraded else "", len(fillers), len(replies), "yes" if avatar else "no")
        return Character(cid, spec, folder, persona, voice_id, wake_words, replies, fillers, avatar, avatar_hash, degraded)

    # ------------------------------------------------------------------ 1. files

    def _step_files(self, folder: Path) -> tuple[CharacterSpec, str, list[str], Path]:
        cid = folder.name
        if not ID_RE.match(cid):
            raise CharacterError("the folder name must be lowercase letters, digits, '-' or '_'")
        try:
            spec = CharacterSpec.model_validate(yaml.safe_load((folder / "character.yaml").read_text(encoding="utf-8")) or {})
        except (yaml.YAMLError, ValidationError) as e:
            raise CharacterError(f"character.yaml is invalid:\n{e}") from e
        persona_file = folder / spec.persona
        if not persona_file.is_file():
            raise CharacterError(f"persona file not found: {spec.persona}")
        persona = persona_file.read_text(encoding="utf-8").strip()
        if not persona:
            raise CharacterError(f"persona file is empty: {spec.persona}")
        ref = folder / spec.voice.reference
        if not ref.is_file():
            raise CharacterError(f"voice sample not found: {spec.voice.reference}")
        if not spec.voice.speaker_only and not spec.voice.transcript.strip():
            raise CharacterError("voice.transcript is required (or set voice.speaker_only: true)")
        if ref.suffix.lower() == ".wav":
            try:
                with wave.open(str(ref), "rb") as w:
                    seconds = w.getnframes() / w.getframerate()
            except (wave.Error, EOFError, OSError) as e:
                raise CharacterError(f"voice sample is not a readable WAV: {e}") from e
            if seconds < 1.5:
                raise CharacterError(f"voice sample is too short ({seconds:.1f}s; use 5-15 s)")
            if seconds > 30:
                log.warning("[%s] voice sample is %.0fs long; 5-15 s clones better and runs faster", cid, seconds)
        wake_words = [w.strip().lower() for w in spec.wake_words if w.strip()] or [spec.name.lower()]
        log.info("[%s] 1/5 files ok (wake words: %s, language: %s)", cid, ", ".join(wake_words), spec.language)
        return spec, persona, wake_words, ref

    # ------------------------------------------------------------------ 2. voice

    def _write_profile(self, cid: str, spec: CharacterSpec, ref: Path, speaker_only: bool) -> None:
        folder = self.profiles_dir / cid
        data = ref.read_bytes()
        target = folder / f"reference{ref.suffix.lower()}"
        if not target.is_file() or target.read_bytes() != data:
            _write_atomic(target, data)
        meta = {
            "name": cid, "profile_id": cid, "ref_audio_filename": target.name,
            "ref_text": spec.voice.transcript.strip(), "x_vector_only_mode": speaker_only,
            "language": LANGUAGE_NAMES.get(spec.language, "Auto"),
        }
        _write_atomic(folder / "meta.json", json.dumps(meta, ensure_ascii=False, indent=2))

    async def _probe(self, voice_id: str) -> bool:
        try:
            chunks = [c async for c in self.tts.stream(PROBE_TEXT, voice_id)]
        except TTSError as e:
            log.warning("voice test failed: %s", e)
            return False
        if not chunks:
            log.warning("voice test failed: the TTS server returned no audio")
            return False
        audio = np.concatenate(chunks)
        seconds, peak = audio.size / self.tts_cfg.sample_rate, int(np.abs(audio.astype(np.int32)).max())
        if seconds < 0.3 or peak < 500:
            log.warning("voice test failed: %.2fs of audio, peak %d (silence?)", seconds, peak)
            return False
        log.info("voice test ok: %.1fs of audio", seconds)
        return True

    async def _step_voice(self, cid: str, spec: CharacterSpec, ref: Path, generated: Path) -> tuple[str, str, bool]:
        voice_id = f"clone:{cid}"
        voice_hash = _sha(hashlib.sha1(ref.read_bytes()).hexdigest(), spec.voice.transcript.strip(), spec.language)
        cached = _read_json(generated / "build.json")
        remembered_fallback = cached.get("voice_hash") == voice_hash and bool(cached.get("speaker_only_fallback"))
        speaker_only = spec.voice.speaker_only or remembered_fallback
        self._write_profile(cid, spec, ref, speaker_only)
        ok = await self._probe(voice_id)
        if not ok and not speaker_only:
            log.warning("[%s] full voice cloning failed; trying the speaker-only mode (lower fidelity)", cid)
            speaker_only = True
            self._write_profile(cid, spec, ref, True)
            ok = await self._probe(voice_id)
        if not ok:
            raise CharacterError("the voice cannot be synthesized (see `docker compose logs tts`); check the sample and transcript")
        degraded = speaker_only and not spec.voice.speaker_only
        log.info("[%s] 2/5 voice profile ready (%s%s)", cid, voice_id, ", speaker-only fallback" if degraded else "")
        return voice_id, voice_hash, degraded

    # ------------------------------------------------------------------ 3. fillers

    async def _step_fillers(self, cid: str, spec: CharacterSpec, voice_id: str, voice_key: str, generated: Path) -> list[bytes]:
        folder = generated / "fillers"
        wanted = {
            f"{_sha(voice_key, voice_id, self.tts_cfg.model, self.tts_cfg.speed, self.tts_cfg.sample_rate, text)[:10]}.wav": text
            for text in spec.fillers if text.strip()
        }
        clips: list[bytes] = []
        rendered = 0
        for name, text in wanted.items():
            path = folder / name
            if not path.is_file():
                try:
                    chunks = [c async for c in self.tts.stream(text, voice_id)]
                    if not chunks:
                        raise TTSError("no audio")
                    folder.mkdir(parents=True, exist_ok=True)
                    write_wav(path, trim_silence(np.concatenate(chunks), self.tts_cfg.sample_rate), self.tts_cfg.sample_rate)
                    rendered += 1
                except TTSError as e:
                    log.warning("[%s] filler %r not rendered: %s", cid, text, e)
                    continue
            try:
                clips.append(decode_wav(path, self.cfg.filler_volume))
            except (OSError, ValueError, EOFError, wave.Error) as e:
                log.warning("[%s] filler %s is unreadable (%s); it will be rendered again next start", cid, name, e)
                path.unlink(missing_ok=True)
        if folder.is_dir():
            for stale in folder.glob("*.wav"):
                if stale.name not in wanted:
                    stale.unlink()
        log.info("[%s] 3/5 fillers: %d ready (%d rendered now)", cid, len(clips), rendered)
        return clips

    # ------------------------------------------------------------------ 4. replies

    async def _step_replies(self, cid: str, spec: CharacterSpec, persona: str, generated: Path) -> dict[str, list[str]]:
        own: dict[str, list[str]] = {}
        for key, lines in spec.replies.items():
            good = [t for t in lines if t.strip() and valid_template(t, REPLY_KEYS[key].placeholders)]
            if len(good) != len(lines):
                log.warning("[%s] reply %r: lines without the required placeholders %s were ignored",
                            cid, key, list(REPLY_KEYS[key].placeholders))
            if good:
                own[key] = good
        missing = [k for k in REPLY_KEYS if k not in own]
        lines_by_key: dict[str, list[str]] = {}
        source = "defaults"
        if missing and self.cfg.generate_replies:
            digest = _sha(spec.name, spec.description, persona, *missing, *(REPLY_KEYS[k].situation for k in missing))
            cache = _read_json(generated / "replies.json")
            if cache.get("hash") == digest and isinstance(cache.get("lines"), dict):
                lines_by_key, source = cache["lines"], "cache"
            else:
                log.info("[%s] writing chat lines with the LLM...", cid)
                lines_by_key = await self._generate_replies(spec, persona, missing)
                if lines_by_key:
                    _write_atomic(generated / "replies.json", json.dumps({"hash": digest, "lines": lines_by_key}, ensure_ascii=False, indent=1))
                    source = "generated"
                else:
                    log.warning("[%s] no chat lines generated; neutral defaults are used until the next start", cid)
        log.info("[%s] 4/5 chat lines: %d own, %d from %s", cid, len(own), len(lines_by_key), source)
        return {**lines_by_key, **own}

    async def _generate_replies(self, spec: CharacterSpec, persona: str, keys: list[str]) -> dict[str, list[str]]:
        situations = "\n".join(f'- "{k}": {REPLY_KEYS[k].situation}'
                               + (f" (keep the placeholders {', '.join('{' + p + '}' for p in REPLY_KEYS[k].placeholders)} exactly as written)"
                                  if REPLY_KEYS[k].placeholders else "") for k in keys)
        prompt = (
            f"Character: {spec.name}. {spec.description}\n\nPersona:\n{persona[:3000]}\n\n"
            "Write short chat lines this character would post in a Discord text channel in these situations:\n"
            f"{situations}\n\n"
            "Answer with one JSON object and nothing else: each situation id maps to a list of 3 different lines. "
            "Each line is one or two sentences, in the first person, fully in character, plain text, under 160 characters. "
            "No emoji and no quotation marks around the line."
        )
        try:
            raw = strip_think(await self.llm.complete([
                ChatMessage.system("You write short in-character lines for fictional characters and answer only with JSON."),
                ChatMessage("user", prompt),
            ]))
            data = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
        except Exception as e:  # noqa: BLE001 - the LLM may be down or answer garbage; defaults are fine
            log.warning("Chat line generation failed: %s: %s", type(e).__name__, e)
            return {}
        result: dict[str, list[str]] = {}
        for key in keys:
            lines = data.get(key) if isinstance(data, dict) else None
            good = [t.strip() for t in (lines if isinstance(lines, list) else []) if isinstance(t, str)
                    and 0 < len(t.strip()) <= 220 and valid_template(t, REPLY_KEYS[key].placeholders)]
            if good:
                result[key] = good[:4]
        return result

    # ------------------------------------------------------------------ 5. avatar

    @staticmethod
    def _step_avatar(cid: str, spec: CharacterSpec, folder: Path) -> tuple[bytes | None, str]:
        path = folder / spec.avatar if spec.avatar else None
        if path is None or not path.is_file():
            log.info("[%s] 5/5 no avatar (the bot keeps its current one)", cid)
            return None, ""
        data = path.read_bytes()
        if not _is_image(data) or len(data) > _MAX_AVATAR_BYTES:
            log.warning("[%s] 5/5 avatar ignored: it must be a PNG/JPEG/GIF/WEBP image under 8 MB", cid)
            return None, ""
        log.info("[%s] 5/5 avatar ok (%d KB)", cid, len(data) // 1024)
        return data, hashlib.sha1(data).hexdigest()
