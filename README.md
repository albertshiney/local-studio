# Local Studio

Make images and videos with AI on your own Mac, in a chat that works like ChatGPT. No account, no API key and no cost per image. After the install it also works offline.

![A chat in Local Studio with a generated video](docs/chat.jpg)

It is a page in your browser on top of two open models:

| | Model | You can add |
|---|---|---|
| **Image** | Z-Image Turbo | One reference picture |
| **Video**, with sound | LTX-2.5 | A first frame, a last frame, and a voice or sound file |

## What you need

- A Mac with Apple silicon. I built and tested it on an M5 Pro with 48 GB of memory. Macs with less than 40 GB use a memory-saving mode that I have not tested.
- About 60 GB of free disk space.
- [Homebrew](https://brew.sh). The installer uses it to add `git`, `uv` and `ffmpeg` if you don't have them.

## Install

Open Terminal and run these one at a time:

```bash
git clone https://github.com/albertshiney/local-studio.git
```

```bash
cd local-studio
```

```bash
./setup.sh
```

The last one downloads about 52 GB of models, so leave it running. If it stops halfway, run it again and it carries on.

## Start it

```bash
./localstudio
```

It opens http://127.0.0.1:4190 in your browser. To stop it, run `./localstudio stop`.

## How to use it

1. Choose **Image** or **Video** in the message box, then the shape and size.
2. Add references with **+**, or drag or paste a file in.
3. Write a prompt and press Enter. When it is done, click **Download**.

You can also turn an image into a video, continue a video from its last frame, or make a result again. Everything you make is in **Library** and in the folder `~/LocalAI/output`.

**How long it takes** on an M5 Pro: about 30 seconds for an image, and a little over 3 minutes for a full-size 5-second video. A 3-second draft takes about 1 minute.

### Tips

- **Every message starts fresh.** The models don't remember the chat, so write the full prompt each time.
- **Ask for one slow action per video.** Fast camera moves smear.
- **Put spoken lines in quotes**, and describe the sound you want.
- **An image reference is redrawn, not copied.** The slider decides whether the model follows your prompt or the picture more. It is not made for putting the same person in a new scene.
- **Start with a draft**, then make the good one again in full size.
- **Close other heavy apps** if a video fails because of memory, especially a language model in LM Studio or Ollama.

## Example: a 3D scroll animation

With Local Studio running, open http://127.0.0.1:4190/scroll/ and scroll. The headphones are a 5-second video made here from two pictures: closed as the first frame, taken apart as the last frame. The page in [`scroll/`](scroll/index.html) moves through the video as you scroll. To use your own clip, turn it into a version that can jump to any frame:

```bash
ffmpeg -i your-video.mp4 -an -c:v libx264 -crf 17 -g 1 -pix_fmt yuv420p scroll/headphones.mp4
```

![Headphones taken apart on the scroll page](docs/scroll.jpg)

## Privacy

The page only listens on your own Mac, and your prompts, pictures and results stay there. Only the installer goes online.

## Settings

| Variable | Default | What it does |
|---|---|---|
| `LOCALAI_HOME` | `~/LocalAI` | Where the models and results are. Set it for both `setup.sh` and `localstudio`. |
| `STUDIO_PORT` | `4190` | The port of the page |

## Licences and credits

The code in this repo is MIT. The models are not part of it and have their own licences:

- [Z-Image Turbo](https://huggingface.co/Tongyi-MAI/Z-Image-Turbo) by Tongyi-MAI: Apache 2.0. Runs with [mflux](https://github.com/filipstrand/mflux).
- [LTX-2.5](https://huggingface.co/Lightricks/LTX-2.5) by Lightricks: [LTX-2.x Community License](https://github.com/Lightricks/LTX-2/blob/main/LICENSE-2_x). Companies with $10 million or more in yearly revenue need a paid licence for commercial use. Read it before you use the videos for work. Runs with [ltx-2-mlx](https://github.com/dgrauet/ltx-2-mlx).

You are responsible for what you make. Don't make videos of real people without their permission, and say when something is AI-made where the law or the platform asks for it.
