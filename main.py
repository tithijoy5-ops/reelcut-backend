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
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

OUTPUT_DIR = "/tmp/reelcut_outputs"
os.makedirs(OUTPUT_DIR, exist_ok=True)
app.mount("/files", StaticFiles(directory=OUTPUT_DIR), name="files")


@app.get("/health")
def health_check():
    return {"status": "ok"}


def download_from_link(video_url: str, src_path: str):
    base_cmd = [
        "yt-dlp",
        "--no-playlist",
        "--no-warnings",
        "--user-agent",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "-f",
        "best[height<=720][ext=mp4]/best[height<=480][ext=mp4]/best[ext=mp4]/best",
        "--merge-output-format",
        "mp4",
        "-o",
        src_path,
    ]

    # Try standard fetch first, then mobile/android client fallback for YouTube
    attempts = [
        base_cmd + [video_url],
        base_cmd + ["--extractor-args", "youtube:player_client=android,web", video_url],
    ]

    last_err = ""
    for cmd in attempts:
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode == 0 and os.path.exists(src_path) and os.path.getsize(src_path) > 0:
            return
        last_err = (proc.stderr or proc.stdout or "").strip()[-400:]

    raise RuntimeError(last_err or "Link download blocked by source platform")


def render_single_clip(args):
    src_path, job_id, idx, start_sec, duration, quality, base_url = args
    width, height = (720, 1280) if quality == "720p" else (360, 640)
    crf = "26" if quality == "720p" else "29"
    out_name = f"{job_id}_reel{idx}_{quality}.mp4"
    out_path = os.path.join(OUTPUT_DIR, out_name)

    vf_chain = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        str(max(0.0, float(start_sec))),
        "-t",
        str(int(duration)),
        "-i",
        src_path,
        "-vf",
        vf_chain,
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-threads",
        "2",
        "-crf",
        crf,
        "-c:a",
        "aac",
        "-b:a",
        "96k",
        "-movflags",
        "+faststart",
        out_path,
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return f"{base_url}/files/{out_name}"


@app.post("/api/generate-5-reels")
async def generate_5_reels(
    video_url: str = Form(default=""),
    start_times: str = Form(...),
    duration: int = Form(...),
    base_url: str = Form(...),
    file: UploadFile | None = File(default=None),
):
    if duration not in (20, 25, 30, 40):
        raise HTTPException(status_code=400, detail="Duration must be 20, 25, 30, or 40")

    try:
        starts = [float(x.strip()) for x in start_times.split(",") if x.strip() != ""][:5]
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid start_times")

    while len(starts) < 5:
        starts.append((starts[-1] + duration + 10) if starts else 5.0)

    job_id = str(uuid.uuid4())[:8]
    src_path = os.path.join(OUTPUT_DIR, f"src_{job_id}.mp4")

    try:
        if file is not None:
            content = await file.read()
            if len(content) > 120 * 1024 * 1024:
                raise HTTPException(
                    status_code=413,
                    detail="ফাইলটি খুব বড় (১২০ MB-এর বেশি)। ফ্রি সার্ভারে দ্রুত প্রসেস করতে ছোট ভিডিও ফাইল দিন।",
                )
            with open(src_path, "wb") as f:
                f.write(content)
        elif video_url:
            download_from_link(video_url.strip(), src_path)
        else:
            raise HTTPException(status_code=400, detail="Provide video_url or upload a file")

        clean_base = base_url.rstrip("/")
        results_map = {
            i: {"clip_index": i, "start_sec": st, "duration": duration}
            for i, st in enumerate(starts, start=1)
        }

        tasks = []
        for i, st in enumerate(starts, start=1):
            tasks.append((src_path, job_id, i, st, duration, "360p", clean_base))
            tasks.append((src_path, job_id, i, st, duration, "720p", clean_base))

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                (t[2], t[5], executor.submit(render_single_clip, t))
                for t in tasks
            ]
            for clip_idx, qual, fut in futures:
                results_map[clip_idx][f"url_{qual}"] = fut.result()

        return {"job_id": job_id, "reels": [results_map[i] for i in range(1, 6)]}

    except HTTPException:
        raise
    except RuntimeError as e:
        raise HTTPException(
            status_code=422,
            detail=f"লিংক থেকে ভিডিও নামানো ব্লক হয়েছে: {str(e)}",
        )
    except subprocess.CalledProcessError:
        raise HTTPException(
            status_code=422,
            detail="ভিডিও কাটার সময় সমস্যা হয়েছে। অনুগ্রহ করে অন্য লিংক বা ছোট MP4 ফাইল দিয়ে চেষ্টা করুন।",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"সার্ভার প্রসেসিং ত্রুটি: {str(e)}")
    finally:
        if os.path.exists(src_path):
            os.remove(src_path)
