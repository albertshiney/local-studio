"""Local Studio: a ChatGPT-style browser page for an image and a video model on your own Mac.

Runs only on this Mac (127.0.0.1). One generation at a time, the rest wait in a queue.
Models and results live in ~/LocalAI (change it with LOCALAI_HOME), chats next to this file.
"""
import json, mimetypes, os, random, re, shutil, signal, subprocess, sys, threading, time, uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from urllib.request import urlopen

from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener()

PORT = int(os.environ.get("STUDIO_PORT", "4190"))
HOME = Path.home()
BASE = Path(os.environ.get("LOCALAI_HOME") or HOME / "LocalAI").expanduser().resolve()
APP = Path(__file__).resolve().parent
OUT, REFS, THUMBS, LOGS = BASE / "output", APP / "refs", APP / "thumbs", APP / "logs"
JOBS_FILE = APP / "jobs.json"
for d in (OUT, REFS, THUMBS, LOGS):
    d.mkdir(parents=True, exist_ok=True)

MFLUX = Path(shutil.which("mflux-generate-z-image-turbo") or HOME / ".local/bin/mflux-generate-z-image-turbo")
LTX = BASE / "ltx-2-mlx/.venv/bin/ltx-2-mlx"
IMAGE_MODEL = BASE / "models/z-image-turbo-q8"
VIDEO_MODEL = BASE / "models/ltx-2.5-q8"
FFMPEG = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
FFPROBE = shutil.which("ffprobe") or "/opt/homebrew/bin/ffprobe"

FPS, IMAGE_STEPS, MAX_SECONDS = 24, 9, 10
MEMORY_GB = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
MAX_UPLOAD = 500 * 1024 * 1024
# Image sides must be multiples of 16, video sides multiples of 64.
SIZES = {
    "image": {
        "standard": {"wide": (1280, 720), "tall": (720, 1280), "portrait": (896, 1120), "square": (1024, 1024)},
        "large": {"wide": (1920, 1088), "tall": (1088, 1920), "portrait": (1280, 1600), "square": (1440, 1440)},
    },
    "video": {
        "draft": {"wide": (768, 448), "tall": (448, 768), "portrait": (512, 640), "square": (576, 576)},
        "full": {"wide": (1280, 704), "tall": (704, 1280), "portrait": (768, 960), "square": (960, 960)},
    },
}
SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
lock = threading.RLock()
wake = threading.Event()
procs = {}


class Bad(Exception):
    """A request problem the person can fix; the text is shown on the page."""


# ---------- jobs ----------
def load_jobs():
    try:
        jobs = json.loads(JOBS_FILE.read_text())
    except (OSError, ValueError):
        return []
    for j in jobs:
        if j["status"] in ("queued", "running"):
            j.update(status="failed", error="The studio was closed before this finished. Run it again.")
    return jobs


jobs = load_jobs()


def save_jobs():
    with lock:
        tmp = JOBS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(jobs, indent=1, ensure_ascii=False))
        tmp.replace(JOBS_FILE)


def work(j):
    return j["width"] * j["height"] * (j["seconds"] * FPS + 1 if j["mode"] == "video" else 1)


def estimate(j):
    """Seconds this will take, from past runs of the same model, else timings measured on an M5 Pro."""
    done = [d for d in jobs if d["status"] == "done" and d["mode"] == j["mode"] and d.get("took")]
    same = [d["took"] for d in done if work(d) == work(j)][-5:]
    if same:
        return sorted(same)[len(same) // 2]
    fixed, rate = (6, 20 / (1280 * 720)) if j["mode"] == "image" else (15, 190 / (1280 * 704 * 121))
    return fixed + rate * work(j)


def outside_run():
    """True when another program is already generating with one of these models."""
    ps = subprocess.run(["ps", "-axo", "args="], capture_output=True, text=True).stdout
    return any(re.match(r"\S*[Pp]ython\S* \S*/(ltx-2-mlx|mflux-generate\S*)( |$)", l) for l in ps.splitlines())


def build_command(j):
    out = OUT / j["output"]
    if j["mode"] == "image":
        cmd = [str(MFLUX), "--model", str(IMAGE_MODEL), "--base-model", "z-image-turbo", f"--prompt={j['prompt']}",
               "--seed", str(j["seed"]), "--width", str(j["width"]), "--height", str(j["height"]),
               "--steps", str(IMAGE_STEPS), "--output", str(out)]
        if j.get("ref"):
            # The model stretches a reference to the output shape, so crop it first.
            fitted = REFS / f"fit_{j['id']}.png"
            with Image.open(REFS / j["ref"]) as im:
                ImageOps.fit(im.convert("RGB"), (j["width"], j["height"]), Image.LANCZOS).save(fitted)
            cmd += ["--image", str(fitted), f"{(j['keep'] + 0.01) / IMAGE_STEPS:.4f}"]
        return cmd
    frames = j["seconds"] * FPS + 1
    cmd = [str(LTX), "a2v" if j.get("audio") else "generate", "--distilled", "--model", str(VIDEO_MODEL),
           f"--prompt={j['prompt']}", "-W", str(j["width"]), "-H", str(j["height"]), "-f", str(frames),
           "--frame-rate", str(FPS), "--seed", str(j["seed"]), "-o", str(out)]
    if j.get("first"):
        cmd += ["--image", str(REFS / j["first"]), "0", "1.0"]
    if j.get("last"):
        cmd += ["--image", str(REFS / j["last"]), str(frames - 1), "1.0"]
    if j.get("audio"):
        # Exactly as long as the clip: trimmed if longer, silence added if shorter.
        fitted = REFS / f"fit_{j['id']}.wav"
        subprocess.run([FFMPEG, "-v", "error", "-y", "-i", str(REFS / j["audio"]), "-vn", "-af", "apad",
                        "-t", f"{frames / FPS:.4f}", "-ar", "48000", "-ac", "2", str(fitted)], check=True)
        cmd += ["--audio", str(fitted)]
    if MEMORY_GB < 40 or work(j) > 1280 * 704 * (7 * FPS + 1):
        cmd.append("--low-ram")  # same picture, much less memory
    return cmd


def note_progress(j, line):
    step = re.search(r"\| (\d+)/(\d+) \[", line)
    n, total = (int(step[1]), int(step[2])) if step else (0, 0)
    if j["mode"] == "image":
        if step:
            j["stage"], j["progress"] = f"Drawing, step {min(n + 1, total)} of {total}", 0.15 + 0.8 * n / total
        return
    if "Encoding prompt" in line:
        j["stage"], j["progress"] = "Reading your prompt", 0.03
    elif "Loading transformer" in line:
        j["stage"], j["progress"] = "Loading the video model", 0.06
    elif step and total == 8:
        j["stage"], j["progress"] = f"Rough pass, step {min(n + 1, 8)} of 8", 0.08 + 0.27 * n / 8
    elif step:
        j["stage"], j["progress"] = f"Sharp pass, step {min(n + 1, total)} of {total}", 0.35 + 0.48 * n / total
    elif "Loading decoders" in line or "Decoding video" in line:
        j["stage"], j["progress"] = "Putting the frames and sound together", 0.85


def explain(tail, code):
    text = "\n".join(tail)
    if re.search(r"out of memory|OutOfMemory|Insufficient Memory", text, re.I) or code in (-9, 137):
        return "The Mac ran out of memory. Close other heavy apps, or pick a smaller size or a shorter clip."
    if "battery" in text.lower():
        return "Generation stopped because the battery is nearly empty. Plug in the charger and run it again."
    last = next((l for l in reversed(tail) if re.search(r"error|exception", l, re.I)), tail[-1] if tail else "")
    return f"The model stopped with an error: {last.strip()[:300] or f'exit code {code}'}"


def run_job(j):
    started = time.time()
    log_path, tail = LOGS / f"{j['id']}.log", []
    try:
        with lock:
            if j["status"] != "running":
                return
        cmd = ["/usr/bin/caffeinate", "-i", *build_command(j)]
        env = {**os.environ, "HF_HUB_OFFLINE": "1", "PYTHONUNBUFFERED": "1", "LTX2_COMPUTE_DTYPE": "float16",
               "PATH": f"/opt/homebrew/bin:{os.environ.get('PATH', '')}"}
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=BASE,
                             start_new_session=True)
        with lock:
            procs[j["id"]] = p
            if j["status"] == "cancelled":
                stop(p)
        buf = b""
        with open(log_path, "w") as log:
            while chunk := p.stdout.read1(4096):
                *lines, buf = re.split(rb"[\r\n]+", buf + chunk)
                for raw in lines:
                    line = raw.decode("utf-8", "replace")
                    if line.strip():
                        log.write(line + "\n")
                        log.flush()
                        tail = (tail + [line])[-40:]
                        with lock:
                            note_progress(j, line)
        code = p.wait()
        with lock:
            if j["status"] == "cancelled":
                (OUT / j["output"]).unlink(missing_ok=True)
            elif code == 0 and (OUT / j["output"]).exists():
                j.update(status="done", progress=1, stage="", took=round(time.time() - started, 1))
            else:
                j.update(status="failed", error=explain(tail, code))
    except Exception as e:  # keep the queue alive whatever happens to one job
        with lock:
            if j["status"] != "cancelled":
                j.update(status="failed", error=f"Could not start the model: {e}")
    finally:
        procs.pop(j["id"], None)
        for f in REFS.glob(f"fit_{j['id']}.*"):
            f.unlink(missing_ok=True)
        save_jobs()


def stop(p):
    def kill():
        try:
            os.killpg(p.pid, signal.SIGTERM)
            for _ in range(24):
                time.sleep(0.25)
                p.poll()
                os.killpg(p.pid, 0)  # raises once every process in the group is gone
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    threading.Thread(target=kill, daemon=True).start()


def worker():
    while True:
        with lock:
            j = next((x for x in jobs if x["status"] == "queued"), None)
        if not j:
            wake.wait(2)
            wake.clear()
            continue
        if outside_run():
            j["stage"] = "Waiting for another generation outside this page to finish"
            time.sleep(3)
            continue
        with lock:
            if j["status"] != "queued":
                continue
            j.update(status="running", started=time.time(), stage="Loading the model", progress=0.01,
                     estimate=round(estimate(j)))
        run_job(j)


# ---------- requests ----------
def ref_kind(name):
    return "audio" if name.endswith(".wav") else "image"


def known_ref(name, kind):
    if not name:
        return None
    if not isinstance(name, str) or not SAFE.match(name) or not (REFS / name).is_file() or ref_kind(name) != kind:
        raise Bad("That reference is no longer there. Add it again.")
    return name


def create_job(b):
    mode = b.get("mode")
    if mode not in SIZES:
        raise Bad("Choose the image or the video model.")
    prompt = str(b.get("prompt") or "").strip()
    if not prompt:
        raise Bad("Write a prompt first.")
    try:
        w, h = SIZES[mode][b["size"]][b["shape"]]
        seed = int(b["seed"]) if str(b.get("seed") or "").strip() else random.randint(1, 999999)
        seconds = max(1, min(MAX_SECONDS, int(b.get("seconds") or 5)))
        keep = max(1, min(IMAGE_STEPS - 1, int(b.get("keep") or 2)))
    except (KeyError, ValueError, TypeError):
        raise Bad("One of the settings is not valid. The seed must be a whole number.")
    if not 0 <= seed < 2**32:
        raise Bad("The seed must be a whole number between 0 and 4294967295.")
    if not re.fullmatch(r"[a-z0-9]{6,32}", str(b.get("chat") or "")):
        raise Bad("Open a chat first, then send the prompt again.")
    j = {"id": uuid.uuid4().hex[:12], "mode": mode, "prompt": prompt, "shape": b["shape"], "size": b["size"],
         "chat": b["chat"], "width": w, "height": h, "seed": seed, "created": time.time(), "status": "queued", "progress": 0,
         "stage": "", "output": f"{mode}_{datetime.now():%Y%m%d_%H%M%S}_{seed}.{'png' if mode == 'image' else 'mp4'}"}
    if mode == "image":
        j["ref"], j["keep"] = known_ref(b.get("ref"), "image"), keep
    else:
        j.update(seconds=seconds, first=known_ref(b.get("first"), "image"), last=known_ref(b.get("last"), "image"),
                 audio=known_ref(b.get("audio"), "audio"))
    with lock:
        if any(x["output"] == j["output"] for x in jobs):
            j["output"] = j["output"].replace(f"_{seed}.", f"_{seed}_{j['id'][:4]}.")
        jobs.append(j)
        save_jobs()
    wake.set()
    return j


def cancel_job(job_id):
    with lock:
        j = next((x for x in jobs if x["id"] == job_id), None)
        if not j or j["status"] not in ("queued", "running"):
            raise Bad("That run has already finished.")
        j.update(status="cancelled", stage="")
        if p := procs.get(job_id):
            stop(p)
        save_jobs()


def delete_chat(chat):
    """Take a chat off the list. Its pictures and videos stay in the output folder and the library."""
    with lock:
        mine = [j for j in jobs if j.get("chat") == chat]
        if any(j["status"] in ("queued", "running") for j in mine):
            raise Bad("Something in this chat is still being made. Stop it first.")
        for j in mine:
            j["hidden"] = True
        save_jobs()


def add_ref(source, name):
    """Turn an uploaded picture or sound into a file both models can read."""
    rid = uuid.uuid4().hex[:12]
    try:
        with Image.open(source) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                flat = Image.new("RGB", im.size, "white")
                flat.paste(im, mask=im.getchannel("A"))
                im = flat
            im = im.convert("RGB")
            im.thumbnail((2560, 2560), Image.LANCZOS)
            im.save(REFS / f"{rid}.png")
            return {"id": f"{rid}.png", "kind": "image", "name": name, "width": im.width, "height": im.height}
    except (OSError, Image.DecompressionBombError):
        pass
    dest = REFS / f"{rid}.wav"
    r = subprocess.run([FFMPEG, "-v", "error", "-y", "-i", str(source), "-vn", "-ar", "48000", "-ac", "2", str(dest)],
                       capture_output=True)
    if r.returncode or not dest.exists() or dest.stat().st_size < 1000:
        dest.unlink(missing_ok=True)
        raise Bad(f"{name} could not be read. Use a picture (JPG, PNG, HEIC, WebP) or a sound file (MP3, WAV, M4A).")
    d = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(dest)],
                       capture_output=True, text=True).stdout.strip()
    return {"id": dest.name, "kind": "audio", "name": name, "duration": round(float(d), 2)}


def library():
    by_name = {j["output"]: j for j in jobs if j["status"] == "done"}
    busy = {j["output"] for j in jobs if j["status"] == "running"}
    items = []
    for f in OUT.iterdir():
        if f.suffix.lower() not in (".png", ".mp4") or f.name in busy or not SAFE.match(f.name):
            continue
        items.append({"file": f.name, "mode": "image" if f.suffix.lower() == ".png" else "video",
                      "time": f.stat().st_mtime, "job": by_name.get(f.name)})
    return sorted(items, key=lambda i: -i["time"])


def thumb(name):
    src, dest = OUT / name, THUMBS / f"{name}.jpg"
    if not dest.exists() or dest.stat().st_mtime < src.stat().st_mtime:
        tmp = THUMBS / f"{uuid.uuid4().hex}.jpg"
        subprocess.run([FFMPEG, "-v", "error", "-y", "-i", str(src), "-frames:v", "1", "-vf", "scale=360:-2",
                        "-q:v", "4", str(tmp)], check=True)
        tmp.replace(dest)
    return dest


_mem = {"at": 0, "names": []}


def loaded_llms():
    """Language models LM Studio holds in memory; they leave too little room for these models."""
    if time.time() - _mem["at"] > 15:
        _mem["at"] = time.time()
        try:
            with urlopen("http://127.0.0.1:1234/api/v0/models", timeout=1) as r:
                _mem["names"] = [m["id"] for m in json.load(r)["data"]
                                 if m.get("state") == "loaded" and m.get("type") != "embeddings"]
        except Exception:
            _mem["names"] = []
    return _mem["names"]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        # Only this Mac's own page may talk to the server, not other websites open in the browser.
        if self.headers.get("Host") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            if self.command != "POST" or self.headers.get("X-Studio") == "1":
                return True
        self.close_connection = True
        self.reply({"error": "Not allowed."}, 403)
        return False

    def send_file(self, path, download=False, cache="no-cache"):
        if not path.is_file():
            return self.reply({"error": "File not found."}, 404)
        size, start, end, status = path.stat().st_size, 0, path.stat().st_size - 1, 200
        if m := re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", "")):
            if m[1]:
                start, end = int(m[1]), min(int(m[2] or end), end)
            elif m[2]:
                start = max(0, size - int(m[2]))
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                return self.end_headers()
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", cache)
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left and (chunk := f.read(min(1 << 20, left))):
                self.wfile.write(chunk)
                left -= len(chunk)

    def do_GET(self):
        if not self.allowed():
            return
        url = urlsplit(self.path)
        parts = [unquote(p) for p in url.path.split("/") if p]
        try:
            if not parts:
                return self.send_file(APP / "index.html")
            if parts == ["scroll"] and not url.path.endswith("/"):
                self.send_response(301)
                self.send_header("Location", "/scroll/")
                self.send_header("Content-Length", "0")
                return self.end_headers()
            if parts[0] == "scroll" and len(parts) < 3 and SAFE.match(parts[-1]):
                return self.send_file(APP / "scroll" / (parts[1] if len(parts) == 2 else "index.html"))
            if parts == ["api", "state"]:
                with lock:
                    items = library()
                    there = {i["file"] for i in items}
                    chats = [dict(j, estimate=j.get("estimate") or round(estimate(j)), missing=j["output"] not in there)
                             for j in jobs if j.get("chat") and not j.get("hidden")]
                    return self.reply({"now": time.time(), "jobs": chats, "library": items,
                                       "loaded": loaded_llms(), "sizes": SIZES, "maxSeconds": MAX_SECONDS})
            if parts == ["api", "estimate"]:
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                w, h = SIZES[q["mode"]][q["size"]][q["shape"]]
                j = {"mode": q["mode"], "width": w, "height": h, "seconds": int(q.get("seconds", 5))}
                with lock:
                    return self.reply({"seconds": round(estimate(j))})
            if len(parts) == 2 and SAFE.match(parts[1]):
                if parts[0] == "files":
                    return self.send_file(OUT / parts[1], download="download" in url.query)
                if parts[0] == "refs":
                    return self.send_file(REFS / parts[1])
                if parts[0] == "thumb" and (OUT / parts[1]).is_file():
                    return self.send_file(thumb(parts[1]))
            self.reply({"error": "Not found."}, 404)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except (KeyError, ValueError, subprocess.CalledProcessError) as e:
            self.reply({"error": str(e)}, 400)

    def do_POST(self):
        if not self.allowed():
            return
        url, length = urlsplit(self.path), int(self.headers.get("Content-Length") or 0)
        try:
            if length > MAX_UPLOAD:
                self.close_connection = True
                raise Bad("That file is larger than 500 MB. Use a shorter or smaller one.")
            if url.path == "/api/ref":
                name = parse_qs(url.query).get("name", ["The file"])[0][:200]
                tmp = REFS / f"upload_{uuid.uuid4().hex}"
                try:
                    with open(tmp, "wb") as f:
                        while length and (chunk := self.rfile.read(min(1 << 20, length))):
                            f.write(chunk)
                            length -= len(chunk)
                    return self.reply(add_ref(tmp, name))
                finally:
                    tmp.unlink(missing_ok=True)
            b = json.loads(self.rfile.read(length) or b"{}")
            if url.path == "/api/run":
                return self.reply(create_job(b))
            if url.path == "/api/cancel":
                cancel_job(b.get("id"))
                return self.reply({"ok": True})
            if url.path == "/api/delete-chat":
                delete_chat(b.get("chat"))
                return self.reply({"ok": True})
            if url.path == "/api/ref-from-result":
                name = str(b.get("file"))
                if not SAFE.match(name) or not (OUT / name).is_file():
                    raise Bad("That result is no longer in the output folder.")
                if not name.endswith(".mp4"):
                    return self.reply(add_ref(OUT / name, name))
                frame = REFS / f"upload_{uuid.uuid4().hex}.png"  # a video hands over its last frame
                try:
                    subprocess.run([FFMPEG, "-v", "error", "-y", "-sseof", "-0.5", "-i", str(OUT / name),
                                    "-update", "1", str(frame)], check=True)
                    return self.reply(add_ref(frame, f"Last frame of {name}"))
                finally:
                    frame.unlink(missing_ok=True)
            self.reply({"error": "Not found."}, 404)
        except Bad as e:
            self.reply({"error": str(e)}, 400)
        except (ValueError, AttributeError, subprocess.CalledProcessError):
            self.reply({"error": "The request could not be read."}, 400)


def shutdown(*_):
    for p in list(procs.values()):
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    os._exit(0)


if __name__ == "__main__":
    missing = [str(p) for p in (MFLUX, LTX, IMAGE_MODEL, VIDEO_MODEL) if not p.exists()]
    if missing:
        sys.exit("Missing: " + ", ".join(missing) + "\nRun ./setup.sh first.")
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    save_jobs()
    threading.Thread(target=worker, daemon=True).start()
    print(f"Local Studio: http://127.0.0.1:{PORT}", flush=True)
    server.serve_forever()
