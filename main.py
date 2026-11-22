import os
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

app = FastAPI(title="Reelcut Fast 5-Reels API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

OUTPUT_DIR = "/tmp/reelcut_outputs"
os.makedirs(OUTPUT_DIR, exist_ok=True)
app.mount("/files", StaticFiles(directory=OUTPUT_DIR), name="files")


def render_single_clip(args):
    src_path, job_id, idx, start_sec, duration, quality, base_url = args
    width, height = (720, 1280) if quality == "720p" else (360, 640)
    crf = "25" if quality == "720p" else "28"
    out_name = f"{job_id}_reel{idx}_{quality}.mp4"
    out_path = os.path.join(OUTPUT_DIR, out_name)

    # Fast input seeking (-ss before -i) + ultrafast preset for lower latency
    vf_chain = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-ss", str(max(0.0, float(start_sec))),
        "-t", str(int(duration)),
        "-i", src_path,
        "-vf", vf_chain,
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", crf,
        "-c:a", "aac",
        "-b:a", "96k",
        "-movflags", "+faststart",
        out_path,
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f"{base_url}/files/{out_name}"


@app.post("/api/generate-5-reels")
async def generate_5_reels(
    video_url: str = Form(default=""),
    start_times: str = Form(...),  # comma-separated 5 start seconds, e.g. "10,65,120,180,240"
    duration: int = Form(...),     # 20, 25, 30, or 40
    base_url: str = Form(...),     # e.g. https://reelcut-backend.onrender.com
    file: UploadFile | None = File(default=None),
):
    if duration not in (20, 25, 30, 40):
        raise HTTPException(status_code=400, detail="Duration must be 20, 25, 30, or 40")

    try:
        starts = [float(x.strip()) for x in start_times.split(",") if x.strip() != ""][:5]
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid start_times")

    while len(starts) < 5:
        starts.append((starts[-1] + duration + 15) if starts else 10.0)

    job_id = str(uuid.uuid4())[:8]
    src_path = os.path.join(OUTPUT_DIR, f"src_{job_id}.mp4")

    try:
        if file is not None:
            with open(src_path, "wb") as f:
                f.write(await file.read())
        elif video_url:
            # Download a lighter/faster source stream instead of heaviest 4K stream
            cmd_dl = [
                "yt-dlp",
                "--no-playlist",
                "-f", "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best",
                "--merge-output-format", "mp4",
                "-o", src_path,
                video_url,
            ]
            subprocess.run(cmd_dl, check=True)
        else:
            raise HTTPException(status_code=400, detail="Provide video_url or upload a file")

        tasks = []
        clean_base = base_url.rstrip("/")
        for i, st in enumerate(starts, start=1):
            tasks.append((src_path, job_id, i, st, duration, "360p", clean_base))
            tasks.append((src_path, job_id, i, st, duration, "720p", clean_base))

        results_map = {i: {"clip_index": i, "start_sec": st, "duration": duration} for i, st in enumerate(starts, start=1)}

        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = []
            for t in tasks:
                futures.append((t[2], t[5], executor.submit(render_single_clip, t)))

            for clip_idx, qual, fut in futures:
                url_out = fut.result()
                results_map[clip_idx][f"url_{qual}"] = url_out

        return {"job_id": job_id, "reels": [results_map[i] for i in range(1, 6)]}

    except subprocess.CalledProcessError:
        raise HTTPException(
            status_code=422,
            detail="এই লিংক থেকে সরাসরি ভিডিও প্রসেস করা যায়নি। দয়া করে ভিডিও ফাইলটি সরাসরি আপলোড করুন।",
        )
    finally:
        if os.path.exists(src_path):
            os.remove(src_path)
