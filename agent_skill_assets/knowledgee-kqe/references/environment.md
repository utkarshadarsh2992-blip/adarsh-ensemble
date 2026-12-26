# Knowledgee Quality Engine · @Knowledgee_hubs

KQE is a local CLI and Manus skill, not a publishing client. Save the `.skill` with **Add to my skills**, or extract its ZIP contents for local testing. Run commands from the directory containing `SKILL.md`. Keep the handoff folders outside the package, under a dedicated persistent channel directory.

## Requirements

Use Linux (or a POSIX system with `fcntl.flock`), Python 3.10+, Pillow, and FFmpeg/ffprobe on PATH. FFmpeg needs `ebur128` with true peak support, `silencedetect`, `blackdetect`, `freezedetect`, and ordinary H.264/AAC decoding. Tests additionally need `lavfi`, `libx264` and the AAC encoder. No Python model SDK, network account, credentials or channel API is needed. Internet access is needed to validate public source and evidence URLs.

```sh
python3 --version
python3 -c 'from PIL import Image; print(Image.__version__)'
ffmpeg -version
ffprobe -version
ffmpeg -hide_banner -filters | grep -E 'ebur128|silencedetect|blackdetect|freezedetect'
```

Only if missing, install FFmpeg via your operating system (Ubuntu: `sudo apt-get install ffmpeg`). If Pillow is missing, use the active Python environment or create a virtual environment outside this folder, then run `python3 -m pip install Pillow`. Tested on Python 3.12, Pillow 13 and FFmpeg 6.1.

## Test and operate

```sh
python3 -B tests/test_kqe.py -v
python3 -B tests/test_kqe.py Integration.test_doorway_pdf_25_and_rewrite
python3 -B tests/test_kqe.py Integration.test_gate_cli_full_workflow_and_stale_inputs
python3 scripts/kqe_engine.py --help
```

The full suite creates synthetic good/bad images, H.264/AAC clips, stems, captions and handoffs in temporary directories. The one live test requests `https://example.com/` and `https://example.com/does-not-exist-404`. `KQE_OFFLINE=1 python3 -B tests/test_kqe.py` explicitly skips that network test; it never bypasses production checks. A skipped test is not a verified pass. Test fixtures contain no publishable approvals or factual endorsements.

Follow [SKILL.md](../SKILL.md) and [the four-agent sequence](agent_integration.md). The CLI resolves media relative to each handoff folder. Allow enough disk space for generated media, and use trusted local inputs. Public HTTP(S) checks reject nonpublic DNS results, embedded credentials and unsafe redirects; use trusted URLs and normal network egress controls. Network availability, DNS and content can change between checks.

Back up the entire channel workspace including its shared registry, each slug's shared state and stage reports. Sibling folders share rules; separate unrelated channels by parent directory. File hashes and locks detect accidental drift during normal operation, not hostile filesystem administrators. Never manually edit generated reports, state, dates or approvals. No code in this skill uploads a video or changes live metadata.
