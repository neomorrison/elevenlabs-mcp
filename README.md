<div align="center">

# elevenlabs-mcp

**An MCP server for the ElevenLabs API: 28 tools for voice, audio and dubbing in Claude Code and any MCP client.**

Text to speech, multi-speaker dialogue, speech to text, voice changing, cloning and design, sound effects, music, noise removal and dubbing.<br>
Audio tools save a file and return its path. Data tools return JSON. Python, FastMCP and the official ElevenLabs SDK.

[Install](#install) &nbsp;·&nbsp; [Tools](#tools) &nbsp;·&nbsp; [Configuration](#configuration) &nbsp;·&nbsp; [How it works](#how-it-works)

[![License: MIT](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square&logo=python&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-server-000?style=flat-square&logo=modelcontextprotocol&logoColor=white)
![uv](https://img.shields.io/badge/uv-managed-de5fe9?style=flat-square&logo=uv&logoColor=white)
[![Stars](https://img.shields.io/github/stars/neomorrison/elevenlabs-mcp?style=flat-square)](https://github.com/neomorrison/elevenlabs-mcp/stargazers)

</div>

## Why

Voice work usually means bouncing between a chat window, the ElevenLabs dashboard and a downloads folder. With this server, the assistant you are already working with can generate the narration, clean up the recording, transcribe it, design a voice for it and dub it, and the files land in one folder with their paths handed back.

It covers the ElevenLabs surface broadly rather than just text to speech, including the account, history and voice library tools you need to manage what you generate.

## Features

- **28 tools** across speech, audio, transcription, voices, models, account, history and dubbing.
- **Files, not blobs.** Audio tools write to an output folder (Desktop by default) and return the absolute path, so other tools and scripts can pick the file up.
- **Sensible defaults.** A default voice (George) and model (`eleven_multilingual_v2`) apply whenever a call leaves them out; both are configurable.
- **Readable errors.** API failures come back to the model as `ElevenLabs API error (status ...)` text instead of crashing the session.
- **Key stays out of the repo.** The API key is read from the environment or a local `.env`.

## Install

Requirements: Python 3.10+, [uv](https://docs.astral.sh/uv/getting-started/installation/) and an [ElevenLabs API key](https://elevenlabs.io/app/settings/api-keys).

```bash
git clone https://github.com/neomorrison/elevenlabs-mcp.git
cd elevenlabs-mcp
uv sync
```

### Claude Code

```bash
# macOS / Linux
claude mcp add elevenlabs -s user -e ELEVENLABS_API_KEY=sk_your_key_here -- uv run --directory /path/to/elevenlabs-mcp elevenlabs-mcp
```

```powershell
# Windows (PowerShell)
claude mcp add elevenlabs -s user -e ELEVENLABS_API_KEY=sk_your_key_here -- uv run --directory C:\path\to\elevenlabs-mcp elevenlabs-mcp
```

`claude mcp list` should show `elevenlabs` as connected. Start a new session and the tools are available. `-s user` makes the server available in every project; use `-s local` for the current project only, or `-s project` to share it through a checked-in `.mcp.json`.

### Claude Desktop and other clients

Add to `claude_desktop_config.json` (or your client's MCP config):

```json
{
  "mcpServers": {
    "elevenlabs": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/elevenlabs-mcp", "elevenlabs-mcp"],
      "env": { "ELEVENLABS_API_KEY": "sk_your_key_here" }
    }
  }
}
```

## Tools

| Category | Tools |
| --- | --- |
| Speech generation | `text_to_speech`, `text_to_dialogue` (multi-speaker) |
| Voice changer | `speech_to_speech` |
| Audio generation | `sound_effects`, `compose_music` |
| Audio cleanup | `audio_isolation` (remove background noise) |
| Transcription | `speech_to_text` (Scribe), `forced_alignment` |
| Voice design and cloning | `design_voice`, `create_voice_from_preview`, `clone_voice` (instant) |
| Voice management | `list_voices`, `get_voice`, `search_voice_library`, `get_default_voice_settings`, `edit_voice_settings`, `delete_voice` |
| Models and account | `list_models`, `get_user_info`, `check_subscription`, `get_usage_stats` |
| History | `list_history`, `get_history_item`, `download_history_audio`, `delete_history_item` |
| Dubbing | `dub_audio`, `get_dubbing_status`, `download_dubbed_audio` |

Things to ask for:

- "Read this paragraph in George's voice and save the mp3."
- "Generate a 10-second sound effect of rain on a tin roof."
- "Transcribe `interview.wav` with speaker diarization."
- "Design a voice: a calm, wise elderly narrator, then save the second preview."
- "Clone a voice named Studio from these three sample files."
- "How many characters do I have left this month?"
- "Dub `intro.mp4` into Spanish."

## Configuration

Set with `-e` in `claude mcp add`, in the client config's `env`, or in a local `.env` (see `.env.example`).

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `ELEVENLABS_API_KEY` | yes | | Your ElevenLabs API key. |
| `ELEVENLABS_MCP_OUTPUT_DIR` | | `~/Desktop` (or `~/elevenlabs_output` if there is no Desktop) | Where generated files are written. `ELEVENLABS_MCP_BASE_PATH` is accepted as an alias. |
| `ELEVENLABS_DEFAULT_VOICE_ID` | | `JBFqnCBsd6RMkjVDRZzb` (George) | Voice used when a call omits `voice_id`. |
| `ELEVENLABS_DEFAULT_MODEL_ID` | | `eleven_multilingual_v2` | Default text to speech model. |

## How it works

**One FastMCP server, one file.** Every tool lives in `src/elevenlabs_mcp/server.py` as a plain function decorated with `@mcp.tool()`, so the docstring and type hints become the schema the model sees. A lazily built, cached `ElevenLabs` client (SDK 2.x) serves all calls, and the key is only checked when the first tool runs.

**Audio goes to disk.** SDK audio calls return byte streams; the server joins them, picks the file extension from the requested `output_format` (mp3, wav, pcm, opus, ulaw), and writes `prefix_YYYYmmdd_HHMMSS_<id>.ext` to the output folder unless you name the file. Voice Design previews arrive base64-encoded and are saved the same way, with their `generated_voice_id` returned next to each path.

**Errors become text.** A `@catch` wrapper turns any exception into a short `ERROR: ...` string (with the HTTP status and body for API errors) and logs the traceback. The model can read the problem and retry, and the session keeps going.

**stdout belongs to the transport.** MCP speaks JSON-RPC over stdio, so the server never prints. Logs go to stderr.

**Dubbing is asynchronous.** Call `dub_audio`, poll `get_dubbing_status` until the status is `dubbed`, then `download_dubbed_audio`.

## Run locally

```bash
uv sync
uv run elevenlabs-mcp                       # run over stdio (Ctrl+C to stop)
uv run mcp dev src/elevenlabs_mcp/server.py # open the MCP Inspector
```

## Project structure

```
src/elevenlabs_mcp/
  __init__.py
  server.py        FastMCP server, helpers and all 28 tools
.env.example       configuration template
pyproject.toml     package metadata and the elevenlabs-mcp entry point
```

## Notes

- Most audio tools make paid ElevenLabs API calls and count against your plan.
- `delete_voice` and `delete_history_item` are permanent.

## Contributing

Issues and pull requests are welcome. Good first additions: streaming text to speech straight to a player, the Conversational AI agent endpoints, pronunciation dictionaries, studio projects, and a small test suite with a mocked client.

If this saved you a trip to the dashboard, a ⭐ helps other people find it.

## Disclaimer

This is an independent, unofficial project. It is not affiliated with or endorsed by ElevenLabs. "ElevenLabs" is a trademark of its owner. Only clone voices you have the right to use.

## License

[MIT](LICENSE)
