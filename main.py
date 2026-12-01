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


@app.get("/")
def root_check():
    return {"status": "ok", "service": "Reelcut API"}


@app.get("/health")
def health_check():
    return {"status": "ok"}


def download_from_link(video_url: str, src_path: str):
    cookie_path = "/etc/secrets/cookies.txt"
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
    if os.path.exists(cookie_path):
        base_cmd.extend(["--cookies", cookie_path])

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

    raise RuntimeError(last_err or "Link download failed")


def render_single_clip(args):
    src_path, job_id, idx, start_sec, duration, base_url = args
    out_name = f"{job_id}_reel{idx}_720p.mp4"
    out_path = os.path.join(OUTPUT_DIR, out_name)

    vf_chain = (
        "scale=720:1280:force_original_aspect_ratio=decrease,"
        "pad=720:1280:(ow-iw)/2:(oh-ih)/2"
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
        "27",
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


@app.post("/api/download-720p")
async def download_720p_video(
    video_url: str = Form(...),
    base_url: str = Form(default="https://reelcut-backend-d7ua.onrender.com"),
):
    clean_url = video_url.strip()
    if not clean_url:
        raise HTTPException(status_code=400, detail="ভিডিও লিংক দিন")

    job_id = str(uuid.uuid4())[:8]
    out_name = f"download_{job_id}_720p.mp4"
    out_path = os.path.join(OUTPUT_DIR, out_name)

    try:
        download_from_link(clean_url, out_path)
        clean_base = (base_url or "https://reelcut-backend-d7ua.onrender.com").rstrip("/")
        return {
            "status": "success",
            "quality": "720p",
            "download_url": f"{clean_base}/files/{out_name}",
            "filename": out_name,
        }
    except RuntimeError as e:
        raise HTTPException(
            status_code=422,
            detail=f"এই লিংক থেকে ভিডিও ডাউনলোড করা যায়নি: {str(e)}",
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"ডাউনলোড এরর: {str(e)}",
        )


@app.post("/api/generate-5-reels")
async def generate_5_reels(
    video_url: str = Form(default=""),
    start_times: str = Form(...),
    duration: int = Form(...),
    base_url: str = Form(default="https://reelcut-backend-d7ua.onrender.com"),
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

        clean_base = (base_url or "https://reelcut-backend-d7ua.onrender.com").rstrip("/")
        tasks = [
            (src_path, job_id, i, st, duration, clean_base)
            for i, st in enumerate(starts, start=1)
        ]

        reels = []
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                (i, st, executor.submit(render_single_clip, t))
                for (i, st), t in zip([(i, st) for i, st in enumerate(starts, start=1)], tasks)
            ]
            for clip_idx, st, fut in futures:
                url_out = fut.result()
                reels.append({
                    "clip_index": clip_idx,
                    "start_sec": st,
                    "duration": duration,
                    "url_720p": url_out,
                    "url_360p": url_out,
                })

        return {"job_id": job_id, "reels": reels}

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
