#!/usr/bin/env python3
import asyncio, base64, json, math, os, pathlib, shutil, subprocess, sys, tarfile, time, urllib.request

WORK = pathlib.Path("work_v2").resolve()
OUT = pathlib.Path("out_v2").resolve()
WORK.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)

token = os.environ["GH_TOKEN"]
repo = os.environ["GITHUB_REPO"]
job_id = os.environ.get("JOB_ID", "v2_job")

# 1. Download bundle.tar.gz from release v2-render-job
req = urllib.request.Request(
    f"https://api.github.com/repos/{repo}/releases/tags/v2-render-job",
    headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "GHA-V2/1.0"},
)
with urllib.request.urlopen(req, timeout=30) as r:
    rel = json.loads(r.read().decode("utf-8"))
asset = next((a for a in rel.get("assets", []) if a["name"] == "bundle.tar.gz"), None)
if not asset:
    raise RuntimeError("Missing bundle.tar.gz in v2-render-job release")

import requests
dl_req = requests.get(
    asset["url"],
    headers={"Authorization": f"Bearer {token}", "Accept": "application/octet-stream", "User-Agent": "GHA-V2/1.0"},
    timeout=60,
    allow_redirects=True,
)
if dl_req.status_code != 200:
    raise RuntimeError(f"Failed downloading bundle.tar.gz: {dl_req.status_code}")
tgz = WORK / "bundle.tar.gz"
tgz.write_bytes(dl_req.content)

bd = WORK / "bundle"
bd.mkdir(exist_ok=True)
with tarfile.open(tgz, "r:gz") as tf:
    tf.extractall(bd)

# 2. Fetch three.min.js locally for WebGL2 3D backdrop
try:
    urllib.request.urlretrieve("https://cdn.jsdelivr.net/npm/three@0.158.0/build/three.min.js", str(bd / "three.min.js"))
    print("THREE_JS:", (bd / "three.min.js").stat().st_size, flush=True)
except Exception as e:
    print("THREE_JS_WARN:", e, flush=True)

meta = json.loads((bd / "meta.json").read_text(encoding="utf-8"))
timed = meta["timed_scenes"]
total_dur = float(meta["total_dur"])
fps = float(meta.get("fps", 24))
html_uri = (bd / "index.html").resolve().as_uri()

chrome_bin = next((p for p in ("/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser") if pathlib.Path(p).exists()), None)
print("CHROME_BIN:", chrome_bin or "playwright-managed", flush=True)

from playwright.async_api import async_playwright
from PIL import Image, ImageChops, ImageStat


async def main_async():
    chk_dir = WORK / "chk_12"
    chk_dir.mkdir(exist_ok=True)
    frames_dir = WORK / "frames"
    frames_dir.mkdir(exist_ok=True)

    chk_times = []
    for i, sc in enumerate(timed):
        sp = sc["end"] - sc["start"]
        chk_times.append(round(sc["start"] + sp * (0.28 if i == 0 else 0.36), 3))
        chk_times.append(round(sc["start"] + sp * 0.78, 3))
    if len(chk_times) > 12:
        step = len(chk_times) / 12.0
        chk_times = [chk_times[int(j * step)] for j in range(12)]
    while len(chk_times) < 12:
        chk_times.append(round(timed[-1]["end"] - 0.2, 3))

    launch_args = ["--no-sandbox", "--mute-audio", "--use-gl=angle", "--use-angle=swiftshader-webgl", "--enable-webgl", "--ignore-gpu-blocklist"]
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path=chrome_bin, headless=True, args=launch_args) if chrome_bin else await p.chromium.launch(headless=True, args=launch_args)

        pg = await b.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
        errors = []
        pg.on("pageerror", lambda err: errors.append(f"PAGEERROR:{err}"))
        await pg.goto(html_uri, wait_until="load", timeout=25000)
        await pg.wait_for_function("() => typeof window.__seek === 'function'", timeout=15000)
        for idx_s, sc in enumerate(timed):
            mid = (sc["start"] + sc["end"]) * 0.5
            await pg.evaluate(f"window.__seek({mid:.4f}); void document.body.offsetHeight;")
            ok_vis = await pg.evaluate(
                f"() => {{ const el = document.getElementById('beat{idx_s}') || document.getElementById('scene{sc['id']}'); if (!el) return false; const st = getComputedStyle(el); const r = el.getBoundingClientRect(); return st.display!=='none' && st.visibility!=='hidden' && parseFloat(st.opacity)>0.5 && r.top<1800 && r.bottom>100; }}"
            )
            if not ok_vis:
                errors.append(f"SCENE_HIDDEN:{sc['id']}")

        cdp = await pg.context.new_cdp_session(pg)
        chk_paths = []
        for idx, t in enumerate(chk_times):
            await pg.evaluate(f"window.__seek({t:.4f}); void document.body.offsetHeight;")
            res = await cdp.send("Page.captureScreenshot", {"format": "png"})
            fp = chk_dir / f"f_{idx:04d}.png"
            fp.write_bytes(base64.b64decode(res["data"]))
            chk_paths.append(fp)
        await pg.close()

        diffs = []
        prev = Image.open(chk_paths[0]).convert("RGB").resize((270, 480))
        for cp in chk_paths[1:]:
            cur = Image.open(cp).convert("RGB").resize((270, 480))
            diffs.append(sum(ImageStat.Stat(ImageChops.difference(prev, cur)).mean) / 3.0)
            prev = cur
        min_d = min(diffs) if diffs else 0.0
        print(f"GHA_AUDIT: errors={errors} min_delta={min_d:.3f}", flush=True)

        n_frames = int(math.ceil(total_dur * fps))
        tabs = []
        for _ in range(4):
            tpg = await b.new_page(viewport={"width": 720, "height": 1280}, device_scale_factor=1)
            await tpg.goto(html_uri, wait_until="load", timeout=25000)
            await tpg.evaluate('document.documentElement.style.zoom = "0.666667";')
            tcdp = await tpg.context.new_cdp_session(tpg)
            tabs.append((tpg, tcdp))

        async def worker(tid, tpg, tcdp):
            for idx in range(tid, n_frames, 4):
                t = idx / fps
                await tpg.evaluate(f"window.__seek({t:.4f}); void document.body.offsetHeight;")
                res = await tcdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 94})
                (frames_dir / f"f_{idx:04d}.jpg").write_bytes(base64.b64decode(res["data"]))

        t0 = time.perf_counter()
        await asyncio.gather(*(worker(i, tp, tc) for i, (tp, tc) in enumerate(tabs)))
        print(f"GHA_CAPTURED {n_frames} frames in {time.perf_counter()-t0:.2f}s", flush=True)
        await b.close()

    inputs = [x for cp in chk_paths for x in ("-i", str(cp))]
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", "xstack=inputs=12:layout=0_0|w0_0|w0+w1_0|w0+w1+w2_0|0_h0|w0_h0|w0+w1_h0|w0+w1+w2_h0|0_h0+h4|w0_h0+h4|w0+w1_h0+h4|w0+w1+w2_h0+h4,scale=2160:-1", "-frames:v", "1", str(OUT / "ai_auto_sheet.png")], check=True)

    mp4_out = OUT / "latest.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-framerate", str(int(fps)),
        "-i", str(frames_dir / "f_%04d.jpg"),
        "-i", str(bd / "ai_audio.mp3"),
        "-vf", "scale=2160:3840:flags=lanczos:in_range=full:out_range=limited,format=yuv420p",
        "-pix_fmt", "yuv420p",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-maxrate", "12M", "-bufsize", "24M",
        "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart",
        str(mp4_out),
    ], check=True)

    picks = [0, len(timed) // 2, len(timed) - 1]
    for name, ti in zip(["ai_auto_f1.png", "ai_auto_f2.png", "ai_auto_f3.png"], picks):
        sp = timed[ti]["end"] - timed[ti]["start"]
        offset = min(1.5, sp * 0.55)
        fi = min(n_frames - 1, int((timed[ti]["start"] + offset) * fps))
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(frames_dir / f"f_{fi:04d}.jpg"), str(OUT / name)], check=True)
    (OUT / "render_meta.json").write_text(json.dumps({"job_id": job_id, "errors": errors, "min_delta": min_d, "n_frames": n_frames}), encoding="utf-8")
    print("GHA_RENDER_DONE:", mp4_out.stat().st_size, flush=True)


asyncio.run(main_async())
