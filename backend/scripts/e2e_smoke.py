"""Live end-to-end smoke test: upload -> Whisper -> Ollama -> render -> download.

Run from the backend directory:

    python scripts/e2e_smoke.py --video ../assets/demo_speech.mp4

This uses the real configured whisper model and the real configured LLM. It
prints truthful progress from the job records and fails loudly if any stage
does not complete.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app.config import settings  # noqa: E402
from app.main import app  # noqa: E402

TERMINAL = {"COMPLETED", "FAILED", "CANCELLED"}


def poll_job(client: TestClient, job_id: str, timeout: float, label: str) -> dict:
    started = time.time()
    last_line = ""
    while time.time() - started < timeout:
        response = client.get(f"/api/jobs/{job_id}")
        response.raise_for_status()
        job = response.json()
        line = f"[{label}] {job['status']:<17} {job['progress']:5.1f}% {job['stage']:<18} {job['message']}"
        if line != last_line:
            print(line, flush=True)
            last_line = line
        if job["status"] in TERMINAL:
            return job
        time.sleep(3)
    raise TimeoutError(f"{label} job {job_id} did not finish within {timeout}s")


def ffprobe(path: Path) -> dict:
    result = subprocess.run(
        [
            settings.ffprobe_binary,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr)
    return json.loads(result.stdout)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", default="../assets/demo_speech.mp4")
    parser.add_argument("--timeout", type=float, default=2400)
    parser.add_argument("--keep", action="store_true", help="Keep the project even if the run fails")
    args = parser.parse_args()

    video = Path(args.video).resolve()
    if not video.exists():
        print(f"Video not found: {video}", file=sys.stderr)
        return 2

    report: dict = {"video": str(video), "stages": {}}

    with TestClient(app) as client:
        health = client.get("/health").json()
        print("Backend health:", json.dumps(health), flush=True)
        if health["status"] != "ok":
            return 2

        capabilities = client.get("/api/system/capabilities").json()
        print(
            "Capabilities: whisper device={device} cuda={cuda} llm={llm}".format(
                device=capabilities["whisper"]["device"],
                cuda=capabilities["whisper"]["cuda_devices"],
                llm=capabilities["llm"]["message"],
            ),
            flush=True,
        )
        report["capabilities"] = capabilities
        if not capabilities["llm"]["healthy"]:
            print("LLM is not healthy; cannot run detection.", file=sys.stderr)
            return 2

        created = client.post(
            "/api/projects",
            json={
                "title": f"E2E demo — {video.stem}",
                "source_type": "upload",
                "settings": {
                    "target_min_sec": 20,
                    "target_max_sec": 60,
                    "max_clips": 3,
                    "style": "auto",
                    "language": "en",
                },
            },
        )
        created.raise_for_status()
        project = created.json()
        project_id = project["id"]
        report["project_id"] = project_id
        print(f"Created project {project_id}", flush=True)

        try:
            with video.open("rb") as handle:
                uploaded = client.post(
                    f"/api/projects/{project_id}/upload",
                    files={"file": (video.name, handle, "video/mp4")},
                )
            if uploaded.status_code >= 400:
                print("Upload failed:", uploaded.text, file=sys.stderr)
                return 1
            project = uploaded.json()
            print(
                f"Uploaded {project['original_filename']} — {project['duration']:.1f}s "
                f"{project['width']}x{project['height']} audio={project['has_audio']}",
                flush=True,
            )
            report["stages"]["upload"] = project

            analysis = client.post(f"/api/projects/{project_id}/analyze")
            analysis.raise_for_status()
            job = poll_job(client, analysis.json()["job"]["id"], args.timeout, "analyze")
            report["stages"]["analyze"] = job
            if job["status"] != "COMPLETED":
                print(f"Analysis failed: {job.get('error')}\nHint: {job.get('hint')}", file=sys.stderr)
                return 1

            transcript = client.get(f"/api/projects/{project_id}/transcript")
            transcript.raise_for_status()
            transcript_data = transcript.json()
            print(
                f"Transcript: language={transcript_data['language']} "
                f"words={transcript_data['word_count']} segments={len(transcript_data['segments'])}",
                flush=True,
            )
            report["transcript"] = {
                "language": transcript_data["language"],
                "words": transcript_data["word_count"],
                "segments": len(transcript_data["segments"]),
                "preview": " ".join(s["text"] for s in transcript_data["segments"][:2])[:400],
            }

            clips_response = client.get(f"/api/projects/{project_id}/clips")
            clips_response.raise_for_status()
            clips = clips_response.json()["items"]
            print(f"AI suggested {len(clips)} clip(s)", flush=True)
            for clip in clips:
                print(
                    f"  - {clip['title']} | {clip['start']:.1f}-{clip['end']:.1f}s "
                    f"| score {clip['composite_score']:.1f} | {clip['category']}",
                    flush=True,
                )
                print(f"    reason: {clip['reason']}", flush=True)
            report["clips"] = clips
            if not clips:
                print("No clips were detected.", file=sys.stderr)
                return 1

            # Approve the top clip; reject a lower-ranked one if present.
            top = clips[0]
            approved = client.post(f"/api/clips/{top['id']}/approve")
            approved.raise_for_status()
            print(f"Approved {top['id']}", flush=True)
            if len(clips) > 1:
                rejected = client.post(f"/api/clips/{clips[1]['id']}/reject")
                rejected.raise_for_status()
                print(f"Rejected {clips[1]['id']}", flush=True)

            render = client.post(
                f"/api/projects/{project_id}/render-approved",
                json={
                    "clip_ids": [top["id"]],
                    "render_settings": {
                        "caption_preset": "modern_podcast",
                        "caption_font": "Arial",
                        "caption_size": 62,
                        "caption_position": "bottom",
                        "caption_margin_v": 280,
                        "highlight_color": "#8B5CF6",
                        "text_color": "#FFFFFF",
                        "outline_color": "#000000",
                        "outline_width": 4.0,
                        "uppercase": False,
                        "word_pop": True,
                        "reframe_mode": "auto",
                        "zoom": False,
                        "normalize_audio": True,
                        "music_volume": 0.12,
                    },
                },
            )
            if render.status_code >= 400:
                print("Render request failed:", render.text, file=sys.stderr)
                return 1
            job = poll_job(client, render.json()["job"]["id"], args.timeout, "render")
            report["stages"]["render"] = job
            if job["status"] != "COMPLETED":
                print(f"Render failed: {job.get('error')}\nHint: {job.get('hint')}", file=sys.stderr)
                return 1

            exports = client.get("/api/exports").json()
            print(f"Exports available: {exports['total']} ({exports['total_bytes'] / 1024**2:.1f} MB)", flush=True)
            report["exports"] = exports
            if not exports["items"]:
                print("No exports listed.", file=sys.stderr)
                return 1

            export = next(item for item in exports["items"] if item["clip_id"] == top["id"])
            output = Path("../assets/e2e_output.mp4").resolve()
            output.parent.mkdir(parents=True, exist_ok=True)
            download = client.get(export["download_url"])
            download.raise_for_status()
            output.write_bytes(download.content)
            probe = ffprobe(output)
            video_stream = next(s for s in probe["streams"] if s["codec_type"] == "video")
            audio_stream = next(s for s in probe["streams"] if s["codec_type"] == "audio")
            print(
                f"Downloaded {output} — {output.stat().st_size / 1024**2:.1f} MB "
                f"{video_stream['width']}x{video_stream['height']} "
                f"{video_stream['codec_name']}/{audio_stream['codec_name']} "
                f"{float(probe['format']['duration']):.1f}s",
                flush=True,
            )
            report["download"] = {
                "path": str(output),
                "bytes": output.stat().st_size,
                "width": video_stream["width"],
                "height": video_stream["height"],
                "video_codec": video_stream["codec_name"],
                "audio_codec": audio_stream["codec_name"],
                "duration": float(probe["format"]["duration"]),
            }
            assert video_stream["width"] == 1080 and video_stream["height"] == 1920
            assert video_stream["codec_name"] == "h264" and audio_stream["codec_name"] == "aac"

            preview = client.get(f"/api/clips/{top['id']}/preview")
            preview.raise_for_status()
            preview_path = Path("../assets/e2e_preview.mp4").resolve()
            preview_path.write_bytes(preview.content)
            print(f"Preview saved {preview_path} ({len(preview.content) / 1024**2:.1f} MB)", flush=True)
            report["preview_bytes"] = len(preview.content)

            thumb = client.get(f"/api/clips/{top['id']}/thumbnail")
            thumb.raise_for_status()
            thumb_path = Path("../assets/e2e_thumbnail.jpg").resolve()
            thumb_path.write_bytes(thumb.content)
            print(f"Thumbnail saved {thumb_path} ({len(thumb.content)} bytes)", flush=True)
            report["thumbnail_bytes"] = len(thumb.content)

            bundle = client.get("/api/exports/bundle", params={"project_id": project_id})
            bundle.raise_for_status()
            bundle_path = Path("../assets/e2e_bundle.zip").resolve()
            bundle_path.write_bytes(bundle.content)
            print(f"ZIP bundle saved {bundle_path} ({len(bundle.content)} bytes)", flush=True)
            report["bundle_bytes"] = len(bundle.content)

            report["ok"] = True
            report_path = Path("../assets/e2e_report.json").resolve()
            report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
            print(f"E2E PASS — report at {report_path}", flush=True)
            return 0
        finally:
            if not args.keep:
                print(f"Project {project_id} kept for inspection in the dashboard.", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
