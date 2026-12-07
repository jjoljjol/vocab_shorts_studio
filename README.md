# Vocab Shorts Studio

**Drop in a vocabulary document — get a vertical 1080×1920 flash-card video for memorising English words.**

A small local web app: it reads a word list out of a PDF, TXT, CSV or Markdown file, lets you fix the entries in a table, and renders a 9:16 MP4 that reveals each word, then its meaning, one after another.

![Vocab Shorts Studio interface](docs/ui-preview.png)

Everything runs on your own machine. Files are parsed and rendered locally and never uploaded anywhere.

## Quick start

```bash
pip install -r requirements.txt
python server.py --open          # → http://127.0.0.1:8765
```

Or use the one-click launchers, which create a virtual environment, install the packages and open the browser for you:

| | |
|---|---|
| macOS / Linux | `./run.sh` |
| Windows | double-click `run.bat` |

Python 3.9 or newer. The internet is only needed for the first install.

### Using it

1. **Upload a document** — drag a PDF, CSV, MD or TXT file in, or press **Load a sample** to try one of the files in `samples/`. Tables are detected automatically; when there is no table, lines like `ubiquitous (adj) present everywhere` are read instead.
2. **Edit the list** — correct or add words and idioms in the table, then set the badge text, title, subtitle, seconds per word, and whether a Day counter appears on the card.
3. **Render** — a progress bar tracks the job; the finished video plays in the browser and can be downloaded as MP4.

## Features

- **Word and idiom cards** — a document is split into vocabulary and phrase sections, each rendered as its own card style.
- **Table-aware parsing** — PDF tables, markdown tables and CSV headers such as `word, part of speech, meaning, example, translation` are recognised by name, not only by column order.
- **Live preview table** — every extracted entry can be edited before rendering, so a bad parse never ends up in the video.
- **Real MP4 output** — 1080×1920, 30 fps, H.264 + AAC, with a softly synthesized background track, ready for Shorts, Reels or TikTok.
- **Adjustable pacing** — seconds per word, per idiom, intro and outro lengths; total length is calculated for you.
- **Optional AI extraction** — for prose without a word list, an OpenAI or Gemini key lets a model pick the key vocabulary and example sentences.
- **No cloud, no account** — a single Python process serves the UI and renders the video.

## Supported documents

| Format | What gets read |
|---|---|
| **PDF** | Tables are detected first; if none is found, text patterns are used. Word and phrase tables across pages are stitched together. |
| **CSV / TSV** | Header row such as `word, pos, meaning, example, translation` (falls back to column order when there is no header). |
| **Markdown** | Markdown tables. |
| **TXT** | `word (adj) meaning`, `word - meaning`, `word: meaning`, or a vertical `word / part of speech / meaning` block. |

A section titled with words like *idioms* or *phrases*, or a part-of-speech cell reading `idiom`, puts an entry on the phrase cards instead of the word cards.

## Video output

| | |
|---|---|
| Resolution | 1080 × 1920 (9:16) |
| Frame rate | 30 fps, H.264 High, `yuv420p` |
| Audio | AAC 44.1 kHz stereo, background music synthesized with numpy |
| Structure | Intro → word cards (prompt, then answer) → phrase cards → outro |
| Length | ≈ 59 s for 20 words at 2.4 s each — computed as `words × seconds per word` |

## Optional: AI extraction

Documents such as an article or a reading passage have no word list to parse. Open **AI vocabulary extraction (optional)** in the upload panel, choose OpenAI or Gemini, and paste an API key. The key is used for that request only and is never written to disk.

You can also set it in the environment instead of typing it in the browser:

```bash
export VSS_AI_PROVIDER=openai        # or gemini
export VSS_AI_KEY=sk-...             # or use OPENAI_API_KEY / GEMINI_API_KEY
python server.py --open
```

Extraction stays optional: without a key the rules-based parser handles the document.

## Project layout

```
vocab-shorts-studio/
├── server.py          # http.server-based API server (standard library only)
├── parser.py          # PDF/CSV/MD/TXT → words and idioms as JSON
├── renderer.py        # 1080×1920 card drawing, audio synthesis, ffmpeg encoding
├── ai_extract.py      # optional OpenAI / Gemini extraction
├── static/index.html  # web UI (dark studio theme, responsive)
├── samples/           # sample documents (CSV, MD, TXT, PDF)
├── docs/              # screenshots
├── requirements.txt   # pillow, numpy, imageio-ffmpeg, pymupdf
└── run.sh / run.bat   # one-click launchers
```

### API

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Web UI |
| POST | `/api/parse` | Upload (`multipart`) or `{filename, data_b64}` → words and idioms JSON |
| POST | `/api/render` | `{words, idioms, settings}` → `{job_id}` (renders in the background) |
| GET | `/api/status?job_id=` | Progress (%), state, estimated time left |
| GET | `/api/download?job_id=` | MP4 download (`&inline=1` streams it for in-browser playback, Range supported) |
| GET | `/api/samples`, POST `/api/sample` | List built-in samples / parse one |
| GET | `/api/health` | Renderer, font and ffmpeg status |

## Troubleshooting

- **“No Korean font found”** — Windows falls back to Malgun Gothic. On Linux install `fonts-noto-cjk` (`sudo apt install fonts-noto-cjk`); macOS uses the system fonts.
- **ffmpeg error** — `pip install --upgrade imageio-ffmpeg` and run it again.
- **Zero words found** — check that the document pairs each word with a meaning, or turn on AI extraction.
- **Port already in use** — pick another one: `python server.py --port 9000`.

## Development

```bash
python -m unittest discover -s tests -v   # parser tests (samples/ are fixtures)
```

CI runs the same tests on Python 3.11 and 3.12 for every push and pull request.

## License

MIT — see [LICENSE](LICENSE).
