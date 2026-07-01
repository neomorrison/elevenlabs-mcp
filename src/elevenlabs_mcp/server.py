"""ElevenLabs MCP server.

A Model Context Protocol server that exposes the ElevenLabs API to MCP clients
such as Claude Code. Audio-producing tools save their output to a configurable
directory (``ELEVENLABS_MCP_OUTPUT_DIR``, defaulting to your Desktop) and return
the absolute path; data tools return pretty-printed JSON.

Built against the ``elevenlabs`` Python SDK (2.x).
"""

from __future__ import annotations

import base64
import functools
import json
import logging
import os
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from dotenv import load_dotenv
from elevenlabs import DialogueInput, ElevenLabs, VoiceSettings
from elevenlabs.core.api_error import ApiError
from mcp.server.fastmcp import FastMCP

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

load_dotenv()

# Never write to stdout: it is the MCP stdio transport. Log to stderr only.
logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s [%(levelname)s] elevenlabs-mcp: %(message)s",
)
logger = logging.getLogger("elevenlabs-mcp")

DEFAULT_VOICE_ID = os.environ.get("ELEVENLABS_DEFAULT_VOICE_ID", "JBFqnCBsd6RMkjVDRZzb")  # "George"
DEFAULT_MODEL_ID = os.environ.get("ELEVENLABS_DEFAULT_MODEL_ID", "eleven_multilingual_v2")
DEFAULT_STS_MODEL_ID = "eleven_multilingual_sts_v2"
DEFAULT_STT_MODEL_ID = "scribe_v1"
DEFAULT_OUTPUT_FORMAT = "mp3_44100_128"

mcp = FastMCP("elevenlabs")

_client: Optional[ElevenLabs] = None


def get_client() -> ElevenLabs:
    """Return a cached ElevenLabs client, constructing it on first use."""
    global _client
    if _client is None:
        api_key = os.environ.get("ELEVENLABS_API_KEY")
        if not api_key:
            raise RuntimeError(
                "ELEVENLABS_API_KEY is not set. Provide it via the MCP server "
                "config (-e ELEVENLABS_API_KEY=sk_...) or your environment."
            )
        _client = ElevenLabs(api_key=api_key)
    return _client


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def output_dir() -> Path:
    """Resolve (and create) the directory where generated files are written."""
    env = os.environ.get("ELEVENLABS_MCP_OUTPUT_DIR") or os.environ.get("ELEVENLABS_MCP_BASE_PATH")
    if env:
        path = Path(env).expanduser()
    else:
        desktop = Path.home() / "Desktop"
        path = desktop if desktop.exists() else Path.home() / "elevenlabs_output"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _ext_for_format(output_format: str) -> str:
    fmt = output_format.lower()
    if fmt.startswith("mp3"):
        return "mp3"
    if fmt.startswith("wav"):
        return "wav"
    if fmt.startswith("pcm"):
        return "pcm"
    if fmt.startswith("opus"):
        return "opus"
    if fmt.startswith(("ulaw", "alaw")):
        return "ulaw"
    return "mp3"


def _save_bytes(data: bytes, prefix: str, ext: str, filename: Optional[str] = None) -> Path:
    """Write bytes to the output directory and return the absolute path."""
    directory = output_dir()
    if filename:
        name = filename if os.path.splitext(filename)[1] else f"{filename}.{ext}"
        path = directory / name
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = directory / f"{prefix}_{stamp}_{uuid.uuid4().hex[:6]}.{ext}"
    path.write_bytes(data)
    return path.resolve()


def _collect(chunks: Any) -> bytes:
    """Concatenate a bytes iterator (as returned by most audio SDK calls)."""
    if isinstance(chunks, (bytes, bytearray)):
        return bytes(chunks)
    return b"".join(chunk for chunk in chunks if chunk)


def _dump(obj: Any) -> Any:
    """Convert pydantic models / lists into JSON-serializable structures."""
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, dict):
        return {k: _dump(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_dump(x) for x in obj]
    return obj


def _json(obj: Any) -> str:
    return json.dumps(_dump(obj), indent=2, default=str, ensure_ascii=False)


def _require_file(path: str) -> Path:
    p = Path(path).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"File not found: {p}")
    return p


def _voice_settings(
    stability: Optional[float],
    similarity_boost: Optional[float],
    style: Optional[float],
    use_speaker_boost: Optional[bool],
    speed: Optional[float],
) -> Optional[VoiceSettings]:
    values = {
        "stability": stability,
        "similarity_boost": similarity_boost,
        "style": style,
        "use_speaker_boost": use_speaker_boost,
        "speed": speed,
    }
    values = {k: v for k, v in values.items() if v is not None}
    return VoiceSettings(**values) if values else None


def _err(exc: Exception) -> str:
    if isinstance(exc, ApiError):
        return f"ERROR: ElevenLabs API error (status {exc.status_code}): {exc.body}"
    return f"ERROR: {type(exc).__name__}: {exc}"


def catch(fn: Callable[..., str]) -> Callable[..., str]:
    """Wrap a tool so exceptions become readable error strings for the model."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> str:
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - surface everything to the model
            logger.exception("Tool %s failed", fn.__name__)
            return _err(exc)

    return wrapper


# --------------------------------------------------------------------------- #
# Audio generation tools (save a file, return the path)
# --------------------------------------------------------------------------- #


@mcp.tool()
@catch
def text_to_speech(
    text: str,
    voice_id: Optional[str] = None,
    model_id: Optional[str] = None,
    output_format: str = DEFAULT_OUTPUT_FORMAT,
    language_code: Optional[str] = None,
    stability: Optional[float] = None,
    similarity_boost: Optional[float] = None,
    style: Optional[float] = None,
    use_speaker_boost: Optional[bool] = None,
    speed: Optional[float] = None,
    seed: Optional[int] = None,
    output_filename: Optional[str] = None,
) -> str:
    """Convert text to speech and save the audio to a file.

    Args:
        text: The text to synthesize.
        voice_id: ElevenLabs voice id (defaults to the configured default voice).
        model_id: TTS model id (default "eleven_multilingual_v2"). Other options
            include "eleven_flash_v2_5" (fast/cheap) and "eleven_turbo_v2_5".
        output_format: e.g. "mp3_44100_128", "mp3_44100_192", "pcm_44100", "wav_44100".
        language_code: ISO code to enforce a language (supported by some models).
        stability / similarity_boost / style / speed: voice setting overrides (0..1;
            speed ~0.7..1.2). use_speaker_boost: bool.
        seed: deterministic generation seed.
        output_filename: optional file name (extension inferred if omitted).

    Returns the absolute path of the saved audio file.
    """
    client = get_client()
    kwargs: dict[str, Any] = {
        "model_id": model_id or DEFAULT_MODEL_ID,
        "output_format": output_format,
    }
    settings = _voice_settings(stability, similarity_boost, style, use_speaker_boost, speed)
    if settings is not None:
        kwargs["voice_settings"] = settings
    if language_code:
        kwargs["language_code"] = language_code
    if seed is not None:
        kwargs["seed"] = seed

    audio = _collect(
        client.text_to_speech.convert(voice_id or DEFAULT_VOICE_ID, text=text, **kwargs)
    )
    path = _save_bytes(audio, "tts", _ext_for_format(output_format), output_filename)
    return (
        f"Saved text-to-speech audio to {path} "
        f"({len(audio):,} bytes, voice={voice_id or DEFAULT_VOICE_ID}, "
        f"model={kwargs['model_id']})."
    )


@mcp.tool()
@catch
def text_to_dialogue(
    dialogue: list[dict],
    model_id: Optional[str] = None,
    output_format: str = DEFAULT_OUTPUT_FORMAT,
    output_filename: Optional[str] = None,
) -> str:
    """Generate multi-speaker dialogue audio from a list of turns.

    Args:
        dialogue: list of turns, each ``{"voice_id": "...", "text": "..."}``.
        model_id: dialogue model id (defaults to "eleven_v3" style dialogue model
            when omitted, letting the API choose).
        output_format: audio output format.
        output_filename: optional output file name.

    Returns the absolute path of the saved audio file.
    """
    client = get_client()
    inputs = [DialogueInput(text=turn["text"], voice_id=turn["voice_id"]) for turn in dialogue]
    kwargs: dict[str, Any] = {"output_format": output_format}
    if model_id:
        kwargs["model_id"] = model_id
    audio = _collect(client.text_to_dialogue.convert(inputs=inputs, **kwargs))
    path = _save_bytes(audio, "dialogue", _ext_for_format(output_format), output_filename)
    return f"Saved dialogue audio ({len(inputs)} turns) to {path} ({len(audio):,} bytes)."


@mcp.tool()
@catch
def speech_to_speech(
    audio_file_path: str,
    voice_id: Optional[str] = None,
    model_id: Optional[str] = None,
    output_format: str = DEFAULT_OUTPUT_FORMAT,
    remove_background_noise: Optional[bool] = None,
    output_filename: Optional[str] = None,
) -> str:
    """Voice changer: transform speech in an audio file to a target voice.

    Args:
        audio_file_path: path to the source audio file.
        voice_id: target voice id (defaults to the configured default voice).
        model_id: STS model id (default "eleven_multilingual_sts_v2").
        output_format: audio output format.
        remove_background_noise: strip background noise before conversion.
        output_filename: optional output file name.

    Returns the absolute path of the converted audio file.
    """
    client = get_client()
    src = _require_file(audio_file_path)
    kwargs: dict[str, Any] = {
        "model_id": model_id or DEFAULT_STS_MODEL_ID,
        "output_format": output_format,
    }
    if remove_background_noise is not None:
        kwargs["remove_background_noise"] = remove_background_noise
    with open(src, "rb") as fh:
        audio = _collect(
            client.speech_to_speech.convert(voice_id or DEFAULT_VOICE_ID, audio=fh, **kwargs)
        )
    path = _save_bytes(audio, "sts", _ext_for_format(output_format), output_filename)
    return f"Saved voice-changed audio to {path} ({len(audio):,} bytes)."


@mcp.tool()
@catch
def sound_effects(
    text: str,
    duration_seconds: Optional[float] = None,
    prompt_influence: Optional[float] = None,
    loop: Optional[bool] = None,
    output_format: str = DEFAULT_OUTPUT_FORMAT,
    output_filename: Optional[str] = None,
) -> str:
    """Generate a sound effect from a text prompt.

    Args:
        text: description of the sound effect, e.g. "distant thunder rolling".
        duration_seconds: desired length (0.5..30). If omitted the model chooses.
        prompt_influence: 0..1 — how strictly to follow the prompt.
        loop: make the effect loopable.
        output_format: audio output format.
        output_filename: optional output file name.

    Returns the absolute path of the saved audio file.
    """
    client = get_client()
    kwargs: dict[str, Any] = {"output_format": output_format}
    if duration_seconds is not None:
        kwargs["duration_seconds"] = duration_seconds
    if prompt_influence is not None:
        kwargs["prompt_influence"] = prompt_influence
    if loop is not None:
        kwargs["loop"] = loop
    audio = _collect(client.text_to_sound_effects.convert(text=text, **kwargs))
    path = _save_bytes(audio, "sfx", _ext_for_format(output_format), output_filename)
    return f"Saved sound effect to {path} ({len(audio):,} bytes)."


@mcp.tool()
@catch
def audio_isolation(audio_file_path: str, output_filename: Optional[str] = None) -> str:
    """Isolate speech from an audio file by removing background noise/music.

    Args:
        audio_file_path: path to the source audio file.
        output_filename: optional output file name.

    Returns the absolute path of the cleaned audio file.
    """
    client = get_client()
    src = _require_file(audio_file_path)
    with open(src, "rb") as fh:
        audio = _collect(client.audio_isolation.convert(audio=fh))
    path = _save_bytes(audio, "isolated", "mp3", output_filename)
    return f"Saved isolated audio to {path} ({len(audio):,} bytes)."


@mcp.tool()
@catch
def compose_music(
    prompt: str,
    music_length_ms: Optional[int] = None,
    model_id: Optional[str] = None,
    output_format: str = DEFAULT_OUTPUT_FORMAT,
    output_filename: Optional[str] = None,
) -> str:
    """Compose music from a text prompt (ElevenLabs Music).

    Args:
        prompt: description of the music, e.g. "upbeat lofi hip hop, mellow piano".
        music_length_ms: desired length in milliseconds (e.g. 30000 for 30s).
        model_id: music model id (API default when omitted).
        output_format: audio output format.
        output_filename: optional output file name.

    Returns the absolute path of the saved audio file.
    """
    client = get_client()
    kwargs: dict[str, Any] = {"prompt": prompt, "output_format": output_format}
    if music_length_ms is not None:
        kwargs["music_length_ms"] = music_length_ms
    if model_id:
        kwargs["model_id"] = model_id
    audio = _collect(client.music.compose(**kwargs))
    path = _save_bytes(audio, "music", _ext_for_format(output_format), output_filename)
    return f"Saved music to {path} ({len(audio):,} bytes)."


# --------------------------------------------------------------------------- #
# Transcription / analysis tools
# --------------------------------------------------------------------------- #


@mcp.tool()
@catch
def speech_to_text(
    audio_file_path: str,
    model_id: str = DEFAULT_STT_MODEL_ID,
    language_code: Optional[str] = None,
    diarize: Optional[bool] = None,
    tag_audio_events: Optional[bool] = None,
    num_speakers: Optional[int] = None,
) -> str:
    """Transcribe an audio file to text (ElevenLabs Scribe).

    Args:
        audio_file_path: path to the audio file to transcribe.
        model_id: STT model id (default "scribe_v1").
        language_code: optional ISO language hint.
        diarize: annotate which speaker said what.
        tag_audio_events: tag non-speech events like (laughter).
        num_speakers: hint for the expected number of speakers.

    Returns the transcription result as JSON (text, language, words with timings).
    """
    client = get_client()
    src = _require_file(audio_file_path)
    kwargs: dict[str, Any] = {"model_id": model_id}
    if language_code:
        kwargs["language_code"] = language_code
    if diarize is not None:
        kwargs["diarize"] = diarize
    if tag_audio_events is not None:
        kwargs["tag_audio_events"] = tag_audio_events
    if num_speakers is not None:
        kwargs["num_speakers"] = num_speakers
    with open(src, "rb") as fh:
        result = client.speech_to_text.convert(file=fh, **kwargs)
    return _json(result)


@mcp.tool()
@catch
def forced_alignment(audio_file_path: str, text: str) -> str:
    """Align a known transcript to audio, returning per-word/character timings.

    Args:
        audio_file_path: path to the audio file.
        text: the exact transcript of the audio.

    Returns alignment data as JSON.
    """
    client = get_client()
    src = _require_file(audio_file_path)
    with open(src, "rb") as fh:
        result = client.forced_alignment.create(file=fh, text=text)
    return _json(result)


# --------------------------------------------------------------------------- #
# Voice design & cloning
# --------------------------------------------------------------------------- #


@mcp.tool()
@catch
def design_voice(
    voice_description: str,
    text: Optional[str] = None,
    model_id: Optional[str] = None,
    auto_generate_text: Optional[bool] = None,
) -> str:
    """Design candidate voices from a text description (Voice Design).

    Generates preview voices and saves each preview's audio to a file. To keep a
    preview permanently, call ``create_voice_from_preview`` with its
    ``generated_voice_id``.

    Args:
        voice_description: description of the desired voice, e.g.
            "an old British narrator with a warm, gravelly tone".
        text: sample text to speak in the previews (>=100 chars recommended).
        model_id: voice-design model id (API default when omitted).
        auto_generate_text: let ElevenLabs generate the preview text.

    Returns JSON listing each preview's generated_voice_id and saved audio path.
    """
    client = get_client()
    kwargs: dict[str, Any] = {"voice_description": voice_description}
    if text:
        kwargs["text"] = text
    if model_id:
        kwargs["model_id"] = model_id
    if auto_generate_text is not None:
        kwargs["auto_generate_text"] = auto_generate_text

    resp = client.text_to_voice.design(**kwargs)
    previews = []
    for prev in resp.previews:
        audio = base64.b64decode(prev.audio_base_64)
        path = _save_bytes(audio, "voice_preview", "mp3")
        previews.append(
            {
                "generated_voice_id": prev.generated_voice_id,
                "file": str(path),
                "duration_secs": getattr(prev, "duration_secs", None),
                "language": getattr(prev, "language", None),
            }
        )
    return _json(
        {
            "previews": previews,
            "next_step": "Call create_voice_from_preview with a chosen generated_voice_id "
            "to save that voice to your library.",
        }
    )


@mcp.tool()
@catch
def create_voice_from_preview(
    voice_name: str,
    voice_description: str,
    generated_voice_id: str,
) -> str:
    """Save a previously designed voice preview as a permanent voice.

    Args:
        voice_name: name for the new voice.
        voice_description: description of the voice.
        generated_voice_id: id returned by ``design_voice``.

    Returns the new voice's id and name as JSON.
    """
    client = get_client()
    voice = client.text_to_voice.create(
        voice_name=voice_name,
        voice_description=voice_description,
        generated_voice_id=generated_voice_id,
    )
    return _json({"voice_id": voice.voice_id, "name": voice.name})


@mcp.tool()
@catch
def clone_voice(
    name: str,
    audio_file_paths: list[str],
    description: Optional[str] = None,
    labels: Optional[dict] = None,
    remove_background_noise: Optional[bool] = None,
) -> str:
    """Instant voice clone: create a new voice from one or more audio samples.

    Args:
        name: name for the cloned voice.
        audio_file_paths: paths to clean sample recordings of the target voice.
        description: optional description.
        labels: optional dict of metadata labels.
        remove_background_noise: clean the samples before cloning.

    Returns the new voice's id as JSON.
    """
    client = get_client()
    paths = [_require_file(p) for p in audio_file_paths]
    kwargs: dict[str, Any] = {"name": name}
    if description:
        kwargs["description"] = description
    if labels:
        kwargs["labels"] = labels
    if remove_background_noise is not None:
        kwargs["remove_background_noise"] = remove_background_noise

    handles = [open(p, "rb") for p in paths]
    try:
        resp = client.voices.ivc.create(files=handles, **kwargs)
    finally:
        for h in handles:
            h.close()
    return _json({"voice_id": resp.voice_id, "name": name})


# --------------------------------------------------------------------------- #
# Voice management
# --------------------------------------------------------------------------- #


@mcp.tool()
@catch
def list_voices(search: Optional[str] = None) -> str:
    """List the voices available in your account.

    Args:
        search: optional case-insensitive substring to filter by name/labels.

    Returns a JSON summary of each voice (id, name, category, labels).
    """
    client = get_client()
    resp = client.voices.get_all()
    voices = []
    for v in resp.voices:
        summary = {
            "voice_id": v.voice_id,
            "name": v.name,
            "category": v.category,
            "labels": v.labels,
            "description": v.description,
        }
        if search:
            haystack = json.dumps(summary, default=str).lower()
            if search.lower() not in haystack:
                continue
        voices.append(summary)
    return _json({"count": len(voices), "voices": voices})


@mcp.tool()
@catch
def get_voice(voice_id: str) -> str:
    """Get full details for a single voice, including its settings.

    Args:
        voice_id: the voice id.

    Returns the voice object as JSON.
    """
    client = get_client()
    voice = client.voices.get(voice_id, with_settings=True)
    return _json(voice)


@mcp.tool()
@catch
def search_voice_library(
    search: Optional[str] = None,
    category: Optional[str] = None,
    gender: Optional[str] = None,
    language: Optional[str] = None,
    page_size: int = 20,
) -> str:
    """Search the shared ElevenLabs voice library (community voices).

    Args:
        search: free-text search.
        category: e.g. "professional", "high_quality", "famous".
        gender: e.g. "male", "female".
        language: language filter.
        page_size: max results to return.

    Returns a JSON summary of matching shared voices.
    """
    client = get_client()
    kwargs: dict[str, Any] = {"page_size": page_size}
    if search:
        kwargs["search"] = search
    if category:
        kwargs["category"] = category
    if gender:
        kwargs["gender"] = gender
    if language:
        kwargs["language"] = language
    resp = client.voices.get_shared(**kwargs)
    voices = [
        {
            "voice_id": getattr(v, "voice_id", None),
            "public_owner_id": getattr(v, "public_owner_id", None),
            "name": getattr(v, "name", None),
            "category": getattr(v, "category", None),
            "gender": getattr(v, "gender", None),
            "accent": getattr(v, "accent", None),
            "language": getattr(v, "language", None),
            "description": getattr(v, "description", None),
            "preview_url": getattr(v, "preview_url", None),
        }
        for v in resp.voices
    ]
    return _json({"count": len(voices), "voices": voices})


@mcp.tool()
@catch
def get_default_voice_settings() -> str:
    """Return the default voice settings used by ElevenLabs."""
    client = get_client()
    return _json(client.voices.settings.get_default())


@mcp.tool()
@catch
def edit_voice_settings(
    voice_id: str,
    stability: Optional[float] = None,
    similarity_boost: Optional[float] = None,
    style: Optional[float] = None,
    use_speaker_boost: Optional[bool] = None,
    speed: Optional[float] = None,
) -> str:
    """Update the settings for a voice (only provided fields are changed).

    Args:
        voice_id: the voice id.
        stability / similarity_boost / style / speed: floats (0..1; speed ~0.7..1.2).
        use_speaker_boost: bool.

    Returns the updated settings as JSON.
    """
    client = get_client()
    current = client.voices.settings.get(voice_id)
    data = current.model_dump()
    overrides = {
        "stability": stability,
        "similarity_boost": similarity_boost,
        "style": style,
        "use_speaker_boost": use_speaker_boost,
        "speed": speed,
    }
    for key, val in overrides.items():
        if val is not None:
            data[key] = val
    settings = VoiceSettings(**{k: v for k, v in data.items() if v is not None})
    client.voices.settings.update(voice_id, request=settings)
    return _json({"voice_id": voice_id, "settings": settings})


@mcp.tool()
@catch
def delete_voice(voice_id: str) -> str:
    """Delete a voice from your account.

    Args:
        voice_id: the voice id to delete.
    """
    client = get_client()
    client.voices.delete(voice_id)
    return f"Deleted voice {voice_id}."


# --------------------------------------------------------------------------- #
# Models & account
# --------------------------------------------------------------------------- #


@mcp.tool()
@catch
def list_models() -> str:
    """List the available ElevenLabs models and their capabilities."""
    client = get_client()
    models = client.models.list()
    summary = [
        {
            "model_id": m.model_id,
            "name": m.name,
            "description": m.description,
            "can_do_text_to_speech": m.can_do_text_to_speech,
            "can_do_voice_conversion": m.can_do_voice_conversion,
            "languages": [getattr(lang, "language_id", lang) for lang in (m.languages or [])],
        }
        for m in models
    ]
    return _json({"count": len(summary), "models": summary})


@mcp.tool()
@catch
def get_user_info() -> str:
    """Get information about the authenticated ElevenLabs user."""
    client = get_client()
    return _json(client.user.get())


@mcp.tool()
@catch
def check_subscription() -> str:
    """Check subscription tier and character usage/remaining for the account."""
    client = get_client()
    sub = client.user.subscription.get()
    data = _dump(sub)
    used = data.get("character_count")
    limit = data.get("character_limit")
    if isinstance(used, int) and isinstance(limit, int):
        data["characters_remaining"] = max(limit - used, 0)
    return _json(data)


@mcp.tool()
@catch
def get_usage_stats(
    start_unix: Optional[int] = None,
    end_unix: Optional[int] = None,
    metric: str = "credits",
    breakdown_type: str = "none",
    aggregation_interval: str = "day",
) -> str:
    """Get character/credit usage statistics over a time window.

    Args:
        start_unix: window start (unix seconds). Defaults to 30 days ago.
        end_unix: window end (unix seconds). Defaults to now.
        metric: one of "credits", "tts_characters", "minutes_used", "request_count".
        breakdown_type: e.g. "none", "voice", "model", "api_keys".
        aggregation_interval: "hour", "day", "week", "month", or "cumulative".

    Returns usage data as JSON.
    """
    client = get_client()
    now = int(time.time())
    start = start_unix if start_unix is not None else now - 30 * 24 * 3600
    end = end_unix if end_unix is not None else now
    result = client.usage.get(
        start_unix=start * 1000,
        end_unix=end * 1000,
        metric=metric,
        breakdown_type=breakdown_type,
        aggregation_interval=aggregation_interval,
    )
    return _json(result)


# --------------------------------------------------------------------------- #
# Generation history
# --------------------------------------------------------------------------- #


@mcp.tool()
@catch
def list_history(
    page_size: int = 20,
    voice_id: Optional[str] = None,
    search: Optional[str] = None,
) -> str:
    """List recent generation history items.

    Args:
        page_size: number of items to return.
        voice_id: filter to a specific voice.
        search: free-text search over history.

    Returns a JSON summary of history items.
    """
    client = get_client()
    kwargs: dict[str, Any] = {"page_size": page_size}
    if voice_id:
        kwargs["voice_id"] = voice_id
    if search:
        kwargs["search"] = search
    resp = client.history.list(**kwargs)
    items = [
        {
            "history_item_id": h.history_item_id,
            "voice_id": h.voice_id,
            "voice_name": h.voice_name,
            "model_id": h.model_id,
            "text": (h.text or "")[:200],
            "date_unix": h.date_unix,
            "source": h.source,
        }
        for h in resp.history
    ]
    return _json({"count": len(items), "history": items})


@mcp.tool()
@catch
def get_history_item(history_item_id: str) -> str:
    """Get metadata for a single history item.

    Args:
        history_item_id: the history item id.
    """
    client = get_client()
    return _json(client.history.get(history_item_id))


@mcp.tool()
@catch
def download_history_audio(history_item_id: str, output_filename: Optional[str] = None) -> str:
    """Download the audio for a history item and save it to a file.

    Args:
        history_item_id: the history item id.
        output_filename: optional output file name.

    Returns the absolute path of the saved audio file.
    """
    client = get_client()
    audio = _collect(client.history.get_audio(history_item_id))
    path = _save_bytes(audio, "history", "mp3", output_filename)
    return f"Saved history audio to {path} ({len(audio):,} bytes)."


@mcp.tool()
@catch
def delete_history_item(history_item_id: str) -> str:
    """Delete a history item.

    Args:
        history_item_id: the history item id to delete.
    """
    client = get_client()
    client.history.delete(history_item_id)
    return f"Deleted history item {history_item_id}."


# --------------------------------------------------------------------------- #
# Dubbing
# --------------------------------------------------------------------------- #


@mcp.tool()
@catch
def dub_audio(
    target_lang: str,
    audio_file_path: Optional[str] = None,
    source_url: Optional[str] = None,
    source_lang: Optional[str] = None,
    name: Optional[str] = None,
    num_speakers: Optional[int] = None,
    watermark: Optional[bool] = None,
) -> str:
    """Start a dubbing job to translate audio/video into another language.

    Provide either a local file or a source URL (e.g. YouTube). Dubbing runs
    asynchronously — poll with ``get_dubbing_status`` and then
    ``download_dubbed_audio``.

    Args:
        target_lang: target language code (e.g. "es", "fr", "de").
        audio_file_path: path to a local audio/video file.
        source_url: URL of the source media (alternative to a file).
        source_lang: source language code (auto-detected if omitted).
        name: optional project name.
        num_speakers: expected number of speakers (0 = auto).
        watermark: apply ElevenLabs watermark.

    Returns the dubbing_id as JSON.
    """
    client = get_client()
    if not audio_file_path and not source_url:
        return "ERROR: provide either audio_file_path or source_url."
    kwargs: dict[str, Any] = {"target_lang": target_lang}
    if source_lang:
        kwargs["source_lang"] = source_lang
    if name:
        kwargs["name"] = name
    if num_speakers is not None:
        kwargs["num_speakers"] = num_speakers
    if watermark is not None:
        kwargs["watermark"] = watermark

    if source_url:
        resp = client.dubbing.create(source_url=source_url, **kwargs)
    else:
        src = _require_file(audio_file_path)  # type: ignore[arg-type]
        with open(src, "rb") as fh:
            resp = client.dubbing.create(file=fh, **kwargs)
    return _json(
        {
            "dubbing_id": resp.dubbing_id,
            "expected_duration_sec": getattr(resp, "expected_duration_sec", None),
            "next_step": "Poll get_dubbing_status until status is 'dubbed', then download_dubbed_audio.",
        }
    )


@mcp.tool()
@catch
def get_dubbing_status(dubbing_id: str) -> str:
    """Get the status and metadata of a dubbing job.

    Args:
        dubbing_id: the dubbing job id.
    """
    client = get_client()
    return _json(client.dubbing.get(dubbing_id))


@mcp.tool()
@catch
def download_dubbed_audio(
    dubbing_id: str,
    language_code: str,
    output_filename: Optional[str] = None,
) -> str:
    """Download the dubbed audio for a completed dubbing job.

    Args:
        dubbing_id: the dubbing job id.
        language_code: the target language code to download.
        output_filename: optional output file name.

    Returns the absolute path of the saved audio file.
    """
    client = get_client()
    audio = _collect(client.dubbing.audio.get(dubbing_id, language_code))
    path = _save_bytes(audio, f"dub_{language_code}", "mp3", output_filename)
    return f"Saved dubbed audio to {path} ({len(audio):,} bytes)."


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main() -> None:
    """Run the MCP server over stdio."""
    logger.info("Starting ElevenLabs MCP server (output dir: %s)", output_dir())
    mcp.run()


if __name__ == "__main__":
    main()
