import os
import subprocess
import uuid
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

app = FastAPI(title="Reelcut Video Cutter API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

OUTPUT_DIR = "/tmp/reelcut_clips"
os.makedirs(OUTPUT_DIR, exist_ok=True)


def get_scale_filter(quality: str) -> str:
    # 9:16 vertical reel resolution
    if quality == "720p":
        return "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2"
    return "scale=360:640:force_original_aspect_ratio=decrease,pad=360:640:(ow-iw)/2:(oh-ih)/2"


@app.post("/api/cut-reel")
async def cut_reel(
    video_url: str = Form(default=""),
    start_sec: float = Form(...),
    duration: int = Form(...),
    quality: str = Form(default="720p"),
    file: UploadFile | None = File(default=None),
):
    if duration not in (20, 25, 30, 40):
        raise HTTPException(status_code=400, detail="Duration must be 20, 25, 30, or 40 seconds")
    if quality not in ("360p", "720p"):
        raise HTTPException(status_code=400, detail="Quality must be 360p or 720p")

    job_id = str(uuid.uuid4())[:8]
    source_path = os.path.join(OUTPUT_DIR, f"src_{job_id}.mp4")
    out_path = os.path.join(OUTPUT_DIR, f"reel_{job_id}_{quality}.mp4")

    try:
        if file is not None:
            with open(source_path, "wb") as f:
                f.write(await file.read())
        elif video_url:
            # yt-dlp fetches source stream/file
            cmd_dl = [
                "yt-dlp",
                "-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
                "--merge-output-format", "mp4",
                "-o", source_path,
                video_url,
            ]
            subprocess.run(cmd_dl, check=True)
        else:
            raise HTTPException(status_code=400, detail="Provide either video_url or upload a file")

        vf_chain = get_scale_filter(quality)
        cmd_cut = [
            "ffmpeg",
            "-y",
            "-ss", str(max(0, start_sec)),
            "-t", str(duration),
            "-i", source_path,
            "-vf", vf_chain,
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "23",
            "-c:a", "aac",
            "-b:a", "128k",
            out_path,
        ]
        subprocess.run(cmd_cut, check=True)

        return FileResponse(
            path=out_path,
            media_type="video/mp4",
            filename=f"reelcut_{duration}s_{quality}.mp4",
        )
    except subprocess.CalledProcessError as e:
        raise HTTPException(status_code=500, detail=f"Video processing failed: {str(e)}")
    finally:
        if os.path.exists(source_path):
            os.remove(source_path)
