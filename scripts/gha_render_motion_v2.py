#!/usr/bin/env python3
import argparse, concurrent.futures, json, math, os, pathlib, shutil, subprocess, tarfile, time, urllib.request

ap = argparse.ArgumentParser()
ap.add_argument("--mode", default="assemble", choices=["preview", "chunk", "assemble"])
ap.add_argument("--chunk", type=int, default=0)
ap.add_argument("--total-chunks", type=int, default=3)
args = ap.parse_args()

WORK = pathlib.Path("work_v2").resolve()
OUT = pathlib.Path("out_v2").resolve()
OUT_CHUNK = pathlib.Path("out_chunk").resolve()
CHUNKS_IN = pathlib.Path("chunks_in").resolve()
WORK.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)
OUT_CHUNK.mkdir(parents=True, exist_ok=True)

token = os.environ["GH_TOKEN"]
repo = os.environ["GITHUB_REPO"]
job_id = os.environ.get("JOB_ID", "v2_job")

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

meta = json.loads((bd / "meta.json").read_text(encoding="utf-8"))
timed = meta["timed_scenes"]
total_dur = float(meta["total_dur"])
fps = float(meta.get("fps", 30))
story = json.loads((bd / "story_data.json").read_text(encoding="utf-8")) if (bd / "story_data.json").exists() else {}
n_frames = int((story.get("scenes") or [{}])[-1].get("endFrame") or math.ceil(total_dur * fps))
chrome_bin = next((p for p in ("/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser") if pathlib.Path(p).exists()), None)

if args.mode == "preview":
    from PIL import Image, ImageChops, ImageStat

    anim_dir = pathlib.Path("anim_styles").resolve()
    films_dir = anim_dir / "src" / "films"
    shutil.copy2(bd / "GeneratedFilm.tsx", films_dir / "GeneratedFilm.tsx")
    if (bd / "story_data.json").exists():
        shutil.copy2(bd / "story_data.json", films_dir / "story_data.json")
    tc = subprocess.run(["npx", "tsc", "--noEmit"], cwd=str(anim_dir), capture_output=True, text=True, timeout=90)
    if tc.returncode != 0:
        print("TSC_ERROR_STDOUT:", tc.stdout[-1200:], flush=True)
        print("TSC_ERROR_STDERR:", tc.stderr[-1200:], flush=True)
        raise RuntimeError("TypeScript check failed for GeneratedFilm.tsx")
    print("TSC_OK!", flush=True)

    chk_dir = WORK / "chk_12"
    chk_dir.mkdir(exist_ok=True)
    chk_times = []
    n_sc = max(1, len(timed))
    per_sc = max(2, math.ceil(12 / n_sc))
    for sc in timed:
        sp = max(0.4, sc["end"] - sc["start"])
        for k in range(per_sc):
            fr = 0.18 + 0.66 * (k / max(1, per_sc - 1))
            chk_times.append(round(sc["start"] + sp * fr, 3))
    if len(chk_times) > 12:
        step = len(chk_times) / 12.0
        chk_times = [chk_times[int(j * step)] for j in range(12)]
    while len(chk_times) < 12:
        chk_times.append(round(max(0.1, timed[-1]["end"] - 0.25), 3))
    chk_frames = [min(max(0, int(round(t * fps))), max(0, n_frames - 1)) for t in chk_times]
    chk_paths = [chk_dir / f"f_{idx:04d}.png" for idx in range(12)]

    preview_js = anim_dir / "_kairo_preview.mjs"
    preview_js.write_text(f"""
import path from "path";
import {{ createRequire }} from "module";
const require = createRequire(import.meta.url);
const {{ bundle }} = require("@remotion/bundler");
const {{ openBrowser, selectComposition, renderStill }} = require("@remotion/renderer");
const frames = {json.dumps(chk_frames)};
const outDir = {json.dumps(str(chk_dir))};
const chromeBin = {json.dumps(chrome_bin)};
const serveUrl = await bundle({{ entryPoint: path.resolve("./src/index.ts") }});
const browser = await openBrowser("chrome", {{
  chromiumOptions: {{ gl: "swangle" }},
  ...(chromeBin ? {{ browserExecutable: chromeBin }} : {{}}),
}});
try {{
  const composition = await selectComposition({{ serveUrl, id: "kairo-anim-film", puppeteerInstance: browser }});
  for (let i = 0; i < frames.length; i++) {{
    const outPath = path.join(outDir, `f_${{String(i).padStart(4, "0")}}.png`);
    await renderStill({{ composition, serveUrl, frame: frames[i], output: outPath, puppeteerInstance: browser, imageFormat: "png", chromiumOptions: {{ gl: "swangle" }} }});
  }}
}} finally {{
  await browser.close({{ silent: true }}).catch(() => {{}});
}}
""", encoding="utf-8")

    t0 = time.perf_counter()
    rp = subprocess.run(["node", str(preview_js)], cwd=str(anim_dir), capture_output=True, text=True, timeout=180)
    if rp.returncode != 0 or not all(fp.exists() for fp in chk_paths):
        print("Fast node preview fallback -> still CLI:", (rp.stderr or rp.stdout)[-400:], flush=True)
        def _one_still(item):
            i, fnum, fp = item
            cmd = ["npx", "remotion", "still", "src/index.ts", "kairo-anim-film", str(fp), f"--frame={fnum}", "--image-format=png", "--gl=swangle", "--quiet"]
            if chrome_bin:
                cmd.append(f"--browser-executable={chrome_bin}")
            subprocess.run(cmd, cwd=str(anim_dir), check=True, timeout=90)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            list(ex.map(_one_still, [(i, chk_frames[i], chk_paths[i]) for i in range(12)]))

    diffs = []
    prev = Image.open(chk_paths[0]).convert("RGB").resize((270, 480))
    for cp in chk_paths[1:]:
        cur = Image.open(cp).convert("RGB").resize((270, 480))
        diffs.append(sum(ImageStat.Stat(ImageChops.difference(prev, cur)).mean) / 3.0)
        prev = cur
    min_d = min(diffs) if diffs else 0.0
    print(f"PREVIEW_OK in {time.perf_counter()-t0:.1f}s | min_delta={min_d:.3f}", flush=True)

    inputs = [x for cp in chk_paths for x in ("-i", str(cp))]
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", "xstack=inputs=12:layout=0_0|w0_0|w0+w1_0|w0+w1+w2_0|0_h0|w0_h0|w0+w1_h0|w0+w1+w2_h0|0_h0+h4|w0_h0+h4|w0+w1_h0+h4|w0+w1+w2_h0+h4,scale=2160:-1", "-frames:v", "1", str(OUT / "ai_auto_sheet.png")], check=True)
    (OUT / "render_meta.json").write_text(json.dumps({"job_id": job_id, "errors": [], "min_delta": min_d, "n_frames": n_frames, "mode": "remotion-preview-qa"}), encoding="utf-8")

elif args.mode == "chunk":
    anim_dir = pathlib.Path("anim_styles").resolve()
    films_dir = anim_dir / "src" / "films"
    shutil.copy2(bd / "GeneratedFilm.tsx", films_dir / "GeneratedFilm.tsx")
    if (bd / "story_data.json").exists():
        shutil.copy2(bd / "story_data.json", films_dir / "story_data.json")
    if args.chunk == 0:
        tc = subprocess.run(["npx", "tsc", "--noEmit"], cwd=str(anim_dir), capture_output=True, text=True, timeout=90)
        if tc.returncode != 0:
            print("TSC_ERROR_STDOUT:", tc.stdout[-1200:], flush=True)
            print("TSC_ERROR_STDERR:", tc.stderr[-1200:], flush=True)
            raise RuntimeError("TypeScript check failed for GeneratedFilm.tsx")
        print("TSC_OK!", flush=True)

    start_f = (n_frames * args.chunk) // args.total_chunks
    end_f = min(n_frames - 1, (n_frames * (args.chunk + 1)) // args.total_chunks - 1)
    chunk_mp4 = OUT_CHUNK / f"chunk_{args.chunk}.mp4"
    cmd = [
        "npx", "remotion", "render", "src/index.ts", "kairo-anim-film", str(chunk_mp4),
        f"--frames={start_f}-{end_f}", "--codec=h264", "--pixel-format=yuv420p",
        "--image-format=png", "--color-space=bt709", "--crf=14", "--muted",
        "--concurrency=1", "--timeout=180000", "--gl=swangle",
    ]
    if chrome_bin:
        cmd.append(f"--browser-executable={chrome_bin}")
    t0 = time.perf_counter()
    rr = None
    for _attempt in range(2):
        rr = subprocess.run(cmd, cwd=str(anim_dir), capture_output=True, text=True, timeout=900)
        if rr.returncode == 0:
            break
        print(f"CHUNK {args.chunk} attempt {_attempt + 1} failed rc={rr.returncode}, retrying...", flush=True)
        time.sleep(2)
    print(f"CHUNK {args.chunk} ({start_f}-{end_f}/{n_frames}) rc={rr.returncode} in {time.perf_counter()-t0:.1f}s", flush=True)
    if rr.returncode != 0:
        print("REMOTION_STDOUT:", rr.stdout[-1200:], flush=True)
        print("REMOTION_STDERR:", rr.stderr[-3000:], flush=True)
        raise RuntimeError(f"Chunk {args.chunk} render failed rc={rr.returncode}")
else:
    from PIL import Image, ImageChops, ImageStat

    chunk_files = [CHUNKS_IN / f"chunk_{k}.mp4" for k in range(args.total_chunks)]
    for cf in chunk_files:
        if not cf.exists():
            raise RuntimeError(f"Missing chunk artifact: {cf}")
    list_txt = WORK / "chunks.txt"
    list_txt.write_text("\n".join(f"file '{cf.as_posix()}'" for cf in chunk_files), encoding="utf-8")
    raw_mp4 = WORK / "raw_remotion.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_txt), "-c", "copy", str(raw_mp4)], check=True)
    print("CONCAT_OK:", raw_mp4.stat().st_size, flush=True)

    chk_dir = WORK / "chk_12"
    chk_dir.mkdir(exist_ok=True)
    chk_times = []
    n_sc = max(1, len(timed))
    per_sc = max(2, math.ceil(12 / n_sc))
    for sc in timed:
        sp = max(0.4, sc["end"] - sc["start"])
        for k in range(per_sc):
            fr = 0.18 + 0.66 * (k / max(1, per_sc - 1))
            chk_times.append(round(sc["start"] + sp * fr, 3))
    if len(chk_times) > 12:
        step = len(chk_times) / 12.0
        chk_times = [chk_times[int(j * step)] for j in range(12)]
    while len(chk_times) < 12:
        chk_times.append(round(max(0.1, timed[-1]["end"] - 0.25), 3))

    pr_dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(raw_mp4)], capture_output=True, text=True)
    vid_dur = float((pr_dur.stdout or "0").strip() or 0) if pr_dur.returncode == 0 else max(1.0, timed[-1]["end"])
    chk_paths = []
    for idx, t in enumerate(chk_times):
        fp = chk_dir / f"f_{idx:04d}.png"
        t_safe = min(max(0.05, t), max(0.1, vid_dur - 0.18))
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw_mp4), "-ss", f"{t_safe:.3f}", "-frames:v", "1", str(fp)], check=False)
        if not fp.exists() and chk_paths:
            shutil.copy2(chk_paths[-1], fp)
        elif not fp.exists():
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw_mp4), "-frames:v", "1", str(fp)], check=True)
        chk_paths.append(fp)

    diffs = []
    prev = Image.open(chk_paths[0]).convert("RGB").resize((270, 480))
    for cp in chk_paths[1:]:
        cur = Image.open(cp).convert("RGB").resize((270, 480))
        diffs.append(sum(ImageStat.Stat(ImageChops.difference(prev, cur)).mean) / 3.0)
        prev = cur
    min_d = min(diffs) if diffs else 0.0
    print(f"GHA_ANIM_AUDIT: errors=[] min_delta={min_d:.3f}", flush=True)

    inputs = [x for cp in chk_paths for x in ("-i", str(cp))]
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", "xstack=inputs=12:layout=0_0|w0_0|w0+w1_0|w0+w1+w2_0|0_h0|w0_h0|w0+w1_h0|w0+w1+w2_h0|0_h0+h4|w0_h0+h4|w0+w1_h0+h4|w0+w1+w2_h0+h4,scale=2160:-1", "-frames:v", "1", str(OUT / "ai_auto_sheet.png")], check=True)

    mp4_out = OUT / "latest.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-i", str(raw_mp4), "-i", str(bd / "ai_audio.mp3"),
        "-vf", "scale=2160:3840:flags=bicubic:in_color_matrix=bt709:out_color_matrix=bt709:in_range=limited:out_range=limited,eq=contrast=1.06:saturation=1.08:gamma=0.98,format=yuv420p",
        "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-maxrate", "7500k", "-bufsize", "15M",
        "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart",
        str(mp4_out),
    ], check=True)

    picks = [0, len(timed) // 2, len(timed) - 1]
    for name, ti in zip(["ai_auto_f1.png", "ai_auto_f2.png", "ai_auto_f3.png"], picks):
        sp = timed[ti]["end"] - timed[ti]["start"]
        ts = min(max(0.05, timed[ti]["start"] + min(1.8, sp * 0.55)), max(0.1, vid_dur - 0.18))
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw_mp4), "-ss", f"{ts:.3f}", "-frames:v", "1", str(OUT / name)], check=False)
        if not (OUT / name).exists():
            shutil.copy2(chk_paths[min(len(chk_paths) - 1, ti)], OUT / name)

    (OUT / "render_meta.json").write_text(json.dumps({"job_id": job_id, "errors": [], "min_delta": min_d, "n_frames": n_frames, "mode": "remotion-20x-parallel"}), encoding="utf-8")
    print("GHA_RENDER_DONE:", mp4_out.stat().st_size, flush=True)
