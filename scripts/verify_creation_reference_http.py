"""Verify the frozen Worker reference workflow with real offline analysis and FFmpeg."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import time

from verify_creation_flow_http import Backend, Journey, ROOT, install_network_guard, require, sha256, write_json


class ReferenceJourney(Journey):
    def fixtures(self):
        for name, video, seconds in (("reference", "testsrc2=size=320x256:rate=15", 4),
                                     ("source", "smptebars=size=320x256:rate=15", 8)):
            target = self.lab / "materials" / (name + ".mp4")
            self.command([self.ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", video,
                          "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", str(seconds),
                          "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                          "-c:a", "aac", "-shortest", str(target)], name + "-generation")
            self.checked(name + "_lavfi", target.is_file(), sha256=sha256(target))

    def tool(self, name, arguments):
        response = self.backend.call("POST", self.prefix + "/tools/" + name, {"args": arguments})
        write_json(self.lab / (name + ".json"), response)
        require(response.get("ok") is True, f"{name}: {response}")
        return response["result"]

    def poll_analysis(self, identifier):
        deadline = time.monotonic() + self.timeout
        previous = None
        while time.monotonic() < deadline:
            response = self.backend.call("GET", "/analyses/" + identifier + "?with_result=true")
            meta = response["analysis"]
            write_json(self.lab / "analysis-latest.json", response)
            if (meta.get("state"), meta.get("stage")) != previous:
                previous = (meta.get("state"), meta.get("stage"))
                print(json.dumps({"analysis": identifier, "state": previous[0], "stage": previous[1]},
                                 ensure_ascii=False), flush=True)
            if meta["state"] in ("succeeded", "partial", "failed", "cancelled"):
                log = self.backend.call("GET", "/analyses/" + identifier + "/log?tail=200")
                write_json(self.lab / "analysis-log.json", log)
                self.checked("real_offline_analysis", meta["state"] in ("succeeded", "partial"),
                             state=meta["state"], error=meta.get("error"), degradations=meta.get("degradations"))
                return meta
            time.sleep(0.5)
        raise TimeoutError("Offline analysis did not finish; see analysis-latest.json")

    def decode(self, snapshot, kind):
        request = snapshot["request"]
        inputs = request["inputs"]
        actual = inputs["shot_mapping"]
        self.checked(kind + "_frozen_reference", request["type"] == "replicate"
                     and inputs["reference_asset_id"] == self.reference_id
                     and len(actual) == len(self.mapping))
        for mapped, expected in zip(actual, self.mapping):
            require(mapped["shot_id"] == expected["shot_id"], "Original shot ID changed")
            require(mapped["source_asset_id"] == self.source_id, "Source asset changed")
            for field in ("reference_start_seconds", "reference_end_seconds", "source_start_seconds", "source_end_seconds"):
                require(abs(mapped[field] - expected[field]) <= 0.0011, f"Frozen mapping changed: {field}")
            require(abs((mapped["source_end_seconds"] - mapped["source_start_seconds"])
                        - (mapped["reference_end_seconds"] - mapped["reference_start_seconds"])) <= 0.0011,
                    "Source/reference duration differs")
        self.checked(kind + "_original_ids_equal_duration", True, mapping=actual)
        files = (snapshot.get("result") or {}).get("output_files") or []
        require(len(files) == 1, "Expected exactly one reference output")
        for index, entry in enumerate(files):
            path = Path(entry["path"] if isinstance(entry, dict) else entry).resolve()
            require(path.is_relative_to(self.lab) and path.is_file(), "Output is not an existing lab artifact")
            probe = json.loads(self.command([self.ffprobe, "-v", "error", "-show_streams", "-show_format",
                                            "-of", "json", str(path)], kind + "-probe"))
            video = next(item for item in probe["streams"] if item["codec_type"] == "video")
            duration = float(probe["format"]["duration"])
            require(abs(duration - self.duration) <= 0.35, f"Output duration {duration} differs from mapping {self.duration}")
            require((video["width"], video["height"]) == (320, 256), "Output frame size changed")
            require(any(item["codec_type"] == "audio" for item in probe["streams"]), "Output audio missing")
            self.command([self.ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", str(path),
                          "-map", "0:v:0", "-map", "0:a?", "-f", "null", "-"], kind + "-full-decode")
            self.checked(kind + "_full_decode", True, path=str(path), duration=duration,
                         mapping_duration=self.duration, width=320, height=256, sha256=sha256(path))

    def run(self):
        self.fixtures()
        self.checked("empty_task_ledger", self.task_ids() == [])
        session = self.backend.call("POST", "/agent/sessions", {
            "workspace": "agent", "material_root": str(self.lab / "materials"),
            "output_dir": str(self.lab / "outputs"),
        })
        self.sid = session["session"]["session_id"]
        self.prefix = "/agent/sessions/" + self.sid
        self.report["session_id"] = self.sid
        assets = self.tool("inspect_materials", {})["assets"]
        self.reference_id = next(item["asset_id"] for item in assets if item["name"] == "reference.mp4")
        self.source_id = next(item["asset_id"] for item in assets if item["name"] == "source.mp4")
        self.checked("distinct_real_assets", self.reference_id != self.source_id, assets=assets)
        brief = self.backend.call("PUT", self.prefix + "/creation/brief", {
            "base_revision": 0, "client_request_id": "reference-brief",
            "content": {"workflow": "replicate", "title": "离线参考复刻验收", "objective": "按真实拆镜等时长映射源视频",
                        "reference_asset_id": self.reference_id, "output_count": 1, "target_duration_seconds": 4.0},
        })
        capability = self.backend.call("GET", "/analyses/capability")
        write_json(self.lab / "analysis-capability.json", capability)
        started = self.continue_step("analyze_reference", "offline-analysis")
        result = started["result"]["result"]
        self.checked("analysis_offline_mode", result.get("offline_only") is True)
        identifier = result["analysis"]["analysis_id"]
        self.report["analysis_id"] = identifier
        meta = self.poll_analysis(identifier)
        require(meta["mode"]["offline_only"] is True and meta["mode"]["vlm"] is False, "Analysis model mode enabled")
        observed = self.tool("observe_reference", {"analysis_id": identifier})
        self.checked("observed_original_analysis", observed["analysis"]["analysis_id"] == identifier)
        shots = self.backend.call("GET", "/analyses/" + identifier + "/shots")["shots"]
        require(shots, "Offline analysis has no shots")
        shot_ids = [item["shot_id"] for item in shots]
        require(len(set(shot_ids)) == len(shot_ids), "Analysis shot IDs are not unique")
        before = self.backend.call("GET", "/analyses/" + identifier + "/adopt-plan")
        self.checked("mapping_requires_confirmation", before["ready"] is False)
        confirmed = self.backend.call("POST", "/analyses/" + identifier + "/confirm", {
            "confirmed_shot_ids": shot_ids,
        })
        stored = self.backend.call("GET", "/analyses/" + identifier + "/confirmation")
        self.checked("confirmed_original_shots", set(stored["confirmation"]["confirmed_shot_ids"]) == set(shot_ids))
        adopted = self.backend.call("GET", "/analyses/" + identifier + "/adopt-plan")
        write_json(self.lab / "analysis-confirmed.json", confirmed)
        write_json(self.lab / "adopt-plan.json", adopted)
        require(adopted["ready"] is True, f"Adoption blocked: {adopted.get('blocked')}")
        self.mapping = []
        for item in adopted["shot_mapping"]:
            length = round(item["reference_end_seconds"] - item["reference_start_seconds"], 3)
            require(length > 0.05, "Actual shot interval is too short for reference plan")
            self.mapping.append({**item, "source_asset_id": self.source_id,
                                 "source_start_seconds": 1.0, "source_end_seconds": round(1.0 + length, 3)})
        require([item["shot_id"] for item in self.mapping] == shot_ids, "Adoption changed shot IDs/order")
        self.duration = sum(item["source_end_seconds"] - item["source_start_seconds"] for item in self.mapping)
        require(self.duration < 10, "Fixture unexpectedly exceeds preview range")
        payload = {"analysis_id": identifier, "reference_asset_id": self.reference_id, "shots": self.mapping,
                   "options": {"width": 320, "height": 256, "fps": 15, "target_duration_seconds": self.duration,
                               "output_count": 1}, "base_plan_revision": 0, "brief_revision": brief["revision"],
                   "client_request_id": "adopt-real-reference", "replace_existing_plan": False}
        plan = self.backend.call("POST", self.prefix + "/creation/reference-plan", payload)
        write_json(self.lab / "reference-plan.json", plan)
        self.checked("reference_plan_original_binding", plan["ready"] is True
                     and plan["plan"]["source"]["reference_binding"]["analysis_id"] == identifier
                     and plan["plan"]["source"]["reference_binding"]["shots"] == self.mapping)
        replay = self.backend.call("POST", self.prefix + "/creation/reference-plan", payload)
        self.checked("reference_plan_replay", replay == plan and self.task_ids() == [])
        preview = self.confirmed_task("preview", "preview")
        rendered = self.confirmed_task("render", "prepare_render")
        self.wait_result_events([preview, rendered])
        final = self.creation()
        write_json(self.lab / "creation-final.json", final)
        self.checked("reference_flow_complete", final["flow"]["state"] == "complete")
        self.checked("exactly_two_tasks", self.task_ids() == sorted([preview, rendered]))
        analyses = self.backend.call("GET", "/analyses")
        self.checked("single_original_analysis", [item["analysis_id"] for item in analyses["analyses"]] == [identifier])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, default=Path("D:/jc18-1115b/dist/jiuri-backend/jiuri-backend.exe"))
    parser.add_argument("--lab", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=240)
    args = parser.parse_args()
    lab, executable = args.lab.resolve(), args.exe.resolve()
    require(lab.is_relative_to((ROOT / "artifacts").resolve()) and not lab.exists(), "Use a new artifacts lab")
    require(executable.is_file(), "Candidate executable missing")
    require(0 < args.timeout <= 300, "Use timeout in (0, 300] seconds")
    lab.mkdir(parents=True)
    for name in ("data", "materials", "outputs", "temp", "cache"):
        (lab / name).mkdir()
    os.environ.update(JIURI_DATA_DIR=str(lab / "data"), JIURI_UPDATE_DISABLE="1", TEMP=str(lab / "temp"),
                      TMP=str(lab / "temp"), HF_HOME=str(lab / "cache"), XDG_CACHE_HOME=str(lab / "cache"),
                      HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PYTHONDONTWRITEBYTECODE="1",
                      NO_PROXY="127.0.0.1,localhost,::1")
    for key in list(os.environ):
        if key.startswith("REA_VLM_") or key in ("OPENAI_API_KEY", "DEEPSEEK_API_KEY", "JIURI_REA_VIDEO_ROOT",
                                                "JIURI_ANALYSIS_PYTHON", "REA_VIDEO_MODELS"):
            os.environ.pop(key, None)
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ[key] = "http://127.0.0.1:9"
    blocked = []
    install_network_guard(blocked)
    ffmpeg_dir = executable.parent / "_internal" / "tools" / "ffmpeg"
    ffmpeg, ffprobe = ffmpeg_dir / "ffmpeg.exe", ffmpeg_dir / "ffprobe.exe"
    require(ffmpeg.is_file() and ffprobe.is_file(), "Candidate FFmpeg/FFprobe missing")
    os.environ["JIURI_FFMPEG_DIR"] = str(ffmpeg_dir)
    config = {"output_dir": str(lab / "outputs"), "ffmpeg_dir": str(ffmpeg_dir)}
    for section in ("llm", "vlm", "tts", "video"):
        config[section] = {"api_key": "", "api_key2": "", "base_url": "http://127.0.0.1:9", "model": ""}
    write_json(lab / "data" / "config.json", config)
    report = {"ok": False, "status": "running", "checks": [], "executable": str(executable),
              "executable_sha256": sha256(executable), "script_sha256": sha256(Path(__file__)),
              "helper_sha256": sha256(Path(__file__).with_name("verify_creation_flow_http.py")),
              "controls": {"legacy_enabled": False, "empty_credentials": True, "offline_analysis": True,
                           "updater_disabled": True, "worker_network_layer_block_verified": False}}
    backend = Backend(lab, executable, args.timeout)
    started = time.monotonic()
    try:
        backend.start()
        report["health"] = backend.call("GET", "/health")
        journey = ReferenceJourney(backend, lab, str(ffmpeg), str(ffprobe), args.timeout, report)
        journey.run()
        journey.checked("harness_network_guard", not blocked)
        journey.checked("frozen_executable_unchanged", sha256(executable) == report["executable_sha256"])
        report.update(ok=True, status="passed", paid_calls=0)
    except Exception as error:
        report.update(status="failed", error=f"{type(error).__name__}: {error}")
        print(report["error"], flush=True)
    finally:
        backend.stop()
        report["elapsed_seconds"] = round(time.monotonic() - started, 2)
        report["blocked_harness_attempts"] = blocked
        write_json(lab / "verification.json", report)
    print(json.dumps({"ok": report["ok"], "checks": len(report["checks"]),
                      "report": str(lab / "verification.json")}, ensure_ascii=False), flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
