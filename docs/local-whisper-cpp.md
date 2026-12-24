# Local voice transcription with whisper.cpp

With `VOICE_PROVIDER=local`, the bot transcribes Telegram voice notes on its own
host with [whisper.cpp](https://github.com/ggml-org/whisper.cpp). No API key or
cloud service is needed. Adapted from upstream's guide
([claude-code-telegram](https://github.com/overwirehq/claude-code-telegram),
MIT).

| Component | Purpose |
|-|-|
| ffmpeg | Converts Telegram's OGG/Opus to 16 kHz mono WAV |
| whisper.cpp (`whisper-cli`) | Runs a Whisper model |
| GGML model file | The model weights, downloaded once |

## 1. Install ffmpeg

```bash
sudo apt install ffmpeg    # Debian, Ubuntu
brew install ffmpeg        # macOS
apk add ffmpeg             # Alpine
```

## 2. Build whisper.cpp

You need a C/C++ toolchain and CMake.

```bash
git clone https://github.com/ggml-org/whisper.cpp.git
cd whisper.cpp
cmake -B build
cmake --build build -j --config Release
sudo cp build/bin/whisper-cli /usr/local/bin/
```

For an NVIDIA GPU, configure with `cmake -B build -DGGML_CUDA=1`. On Apple
Silicon, Metal is used without a flag.

The default build loads shared libraries from the build directory, so keep that
directory, or add `-DBUILD_SHARED_LIBS=OFF` to the configure step to get a
program that can be copied on its own.

## 3. Download a model

| Model | Size on disk | Notes |
|-|-|-|
| `tiny` | about 75 MB | Fastest, least accurate |
| `base` | about 142 MB | The default |
| `small` | about 466 MB | More accurate |
| `medium` | about 1.5 GB | Slow on a CPU |
| `large-v3` | about 3 GB | Most accurate, slowest |

Use a multilingual model: the ones ending in `.en` only understand English.

```bash
mkdir -p ~/.cache/whisper-cpp
curl -L -o ~/.cache/whisper-cpp/ggml-base.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.bin
```

## 4. Configure the bot

```bash
VOICE_PROVIDER=local
# Only if whisper-cli is not on the bot's PATH
WHISPER_CPP_BINARY_PATH=/path/to/whisper-cli
# A name (~/.cache/whisper-cpp/ggml-{name}.bin) or a path to a model file
WHISPER_CPP_MODEL_PATH=base
```

`~` means the home directory of the user the bot runs as. Restart the bot after
changing these.

Replies are text only unless `OPENROUTER_API_KEY` is also set, as speech comes
from OpenRouter.

## 5. Check the setup

```bash
ffmpeg -f lavfi -i "sine=frequency=440:duration=2" -ar 16000 -ac 1 test.wav
whisper-cli -m ~/.cache/whisper-cpp/ggml-base.bin -f test.wav --no-timestamps -l auto
```

Both should run without errors; a tone has no words to transcribe.

## What the bot runs

The audio is written to a temporary directory, converted and transcribed, and the
directory is deleted, also after an error. ffmpeg is told the input is OGG and
may open local files only. Neither program gets the bot's environment beyond
`PATH`, `HOME`, `TMPDIR`, the locale, `LD_LIBRARY_PATH` and
`CUDA_VISIBLE_DEVICES`. Each is stopped after 120 seconds. Messages are handled
one at a time, so a slow model delays the next one. The language is detected
automatically but not passed to Claude.

## Troubleshooting

The startup log names what is missing when a voice note gets the "not set up"
reply:

- **program not found**: install `whisper-cli` on the `PATH` or set
  `WHISPER_CPP_BINARY_PATH`.
- **ffmpeg not found**: see step 1.
- **model file not found**: see step 3.

When a note fails to transcribe, the log gives the program and its exit code but
not its output, which can quote what was said. Run the commands in step 5 by
hand to see the error.

For poor accuracy try a larger model; for slow transcription a smaller one or a
GPU build.
