"""
FLIR A70 열화상 카메라 - 로컬 웹 서버
실행: python web_server.py
접속: http://localhost:8000
"""

import asyncio
import base64
import io
import json
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from spinnaker_capture import SpinnakerThermalCapture

# ─────────────────────────────────────────────
# 앱 초기화
# ─────────────────────────────────────────────
app = FastAPI(title="FLIR Thermal Camera")

CAPTURED_DIR = Path(__file__).parent / "captured"
CAPTURED_DIR.mkdir(exist_ok=True)

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
app.mount("/captured", StaticFiles(directory=str(CAPTURED_DIR)), name="captured")

# ─────────────────────────────────────────────
# 전역 카메라 상태
# ─────────────────────────────────────────────
_lock = threading.Lock()

state = {
    "camera": None,           # SpinnakerThermalCapture 인스턴스
    "connected": False,
    "ir_format": None,
    "scale": None,
    # 마지막 촬영 결과
    "last_capture": None,     # dict | None
    "last_temp": None,        # np.ndarray | None  - ROI 계산용 온도 배열
    # 자동 촬영
    "auto_running": False,
    "auto_count": 0,
    "auto_total": None,
    "auto_interval": 60,
    "_auto_stop": threading.Event(),
    # 실시간 스트리밍
    "stream_running": False,
    "stream_fps": 2.0,
    "stream_frame": None,     # bytes (JPEG) | None
    "stream_stats": None,     # 최신 프레임 온도 통계 dict | None
    "_stream_lock": threading.Lock(),
    # 로그 (최신 20건)
    "logs": [],
}

# ─────────────────────────────────────────────
# 컬러맵 안정화 - 지수 이동 평균 (EMA)
# ─────────────────────────────────────────────
# alpha: 낮을수록 색상 변화가 느리고 안정적 (0.05 = 약 20프레임에 걸쳐 천천히 반영)
_EMA_ALPHA = 0.05
_ema = {"min": None, "max": None}


def _add_log(msg: str):
    ts = datetime.now().strftime("%H:%M:%S")
    entry = f"[{ts}] {msg}"
    print(entry)
    with _lock:
        state["logs"].append(entry)
        if len(state["logs"]) > 20:
            state["logs"].pop(0)


# ─────────────────────────────────────────────
# 헬퍼 - raw → colormap (공통 렌더링)
# ─────────────────────────────────────────────
def _render_colormap(raw: np.ndarray, temp: np.ndarray) -> np.ndarray:
    """
    temp → JET 컬러맵 BGR 이미지.
    EMA로 정규화 범위를 서서히 갱신 → 색상이 갑자기 바뀌지 않음.
    """
    f_min = float(temp.min())
    f_max = float(temp.max())

    # 첫 프레임이면 초기화, 이후부터는 EMA 갱신
    if _ema["min"] is None:
        _ema["min"] = f_min
        _ema["max"] = f_max
    else:
        _ema["min"] = _EMA_ALPHA * f_min + (1 - _EMA_ALPHA) * _ema["min"]
        _ema["max"] = _EMA_ALPHA * f_max + (1 - _EMA_ALPHA) * _ema["max"]

    n_min = _ema["min"]
    n_max = _ema["max"]
    span  = n_max - n_min if n_max > n_min else 1.0

    clipped    = np.clip(temp, n_min, n_max)
    normalized = ((clipped - n_min) / span * 255).astype(np.uint8)
    colormap   = cv2.applyColorMap(normalized, cv2.COLORMAP_JET)

    t_min, t_max, t_mean = temp.min(), temp.max(), temp.mean()

    def put(text, y):
        cv2.putText(colormap, text, (10, y),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3)
        cv2.putText(colormap, text, (10, y),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)

    put(f"Min:{t_min:.1f}C  Max:{t_max:.1f}C  Avg:{t_mean:.1f}C", 22)
    return colormap


def _raw_to_b64png(raw: np.ndarray, temp: np.ndarray) -> str:
    colormap = _render_colormap(raw, temp)
    ok, buf = cv2.imencode(".png", colormap)
    return base64.b64encode(buf.tobytes()).decode() if ok else ""


def _visual_to_b64png(visual: np.ndarray) -> str:
    """실화상 BGR ndarray → base64 PNG"""
    ok, buf = cv2.imencode(".png", visual)
    return base64.b64encode(buf.tobytes()).decode() if ok else ""


def _raw_to_jpeg(raw: np.ndarray, temp: np.ndarray, quality: int = 75) -> bytes | None:
    """raw → JPEG bytes (스트리밍용)"""
    colormap = _render_colormap(raw, temp)
    ok, buf = cv2.imencode(".jpg", colormap, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else None


# ─────────────────────────────────────────────
# 단일 촬영 공통 로직
# ─────────────────────────────────────────────
def _do_capture(label: str = "") -> dict | None:
    with _lock:
        cam: SpinnakerThermalCapture = state["camera"]
        if cam is None or not state["connected"]:
            _add_log("카메라가 연결되지 않았습니다.")
            return None
        if state["stream_running"]:
            _add_log("스트리밍 중에는 단일 촬영을 할 수 없습니다.")
            return None

    raw, temp, w, h, visual = cam.capture_image()
    if raw is None:
        _add_log("촬영 실패")
        return None

    # 파일 저장
    saved = cam.save_image(raw, temp, save_dir=str(CAPTURED_DIR), visual_data=visual)

    img_b64    = _raw_to_b64png(raw, temp)
    visual_b64 = _visual_to_b64png(visual) if visual is not None else ""

    result = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "width": w,
        "height": h,
        "ir_format": cam.ir_format_symbolic,
        "scale": cam.scale_k_per_count,
        "temp_min": round(float(temp.min()), 2),
        "temp_max": round(float(temp.max()), 2),
        "temp_mean": round(float(temp.mean()), 2),
        "temp_median": round(float(np.median(temp)), 2),
        "raw_min": int(raw.min()),
        "raw_max": int(raw.max()),
        "img_b64": img_b64,
        "visual_b64": visual_b64,
        "has_visual": visual is not None,
        "files": saved or {},
    }

    with _lock:
        state["last_capture"] = result
        state["last_temp"]    = temp   # ROI 계산에 사용

    _add_log(
        f"{label or '단일'} 촬영 완료 | "
        f"avg={result['temp_mean']:.1f}°C  "
        f"({result['temp_min']:.1f}~{result['temp_max']:.1f}°C)"
    )
    return result


# ─────────────────────────────────────────────
# 실시간 스트리밍 스레드
# ─────────────────────────────────────────────
def _stream_thread(fps: float):
    with _lock:
        cam: SpinnakerThermalCapture = state["camera"]

    if cam is None:
        _add_log("스트리밍 오류: 카메라 없음")
        with _lock:
            state["stream_running"] = False
        return

    # 스트림 시작 시 EMA 초기화 - 이전 단일 촬영의 온도 범위가 잔류하면 전체 화면이 한 색깔로 나옴
    _ema["min"] = None
    _ema["max"] = None

    if not cam.configure_continuous_mode():
        _add_log("Continuous 모드 설정 실패 - 스트리밍 중단")
        with _lock:
            state["stream_running"] = False
        return

    if not cam.start_streaming():
        _add_log("연속 취득 시작 실패 - 스트리밍 중단")
        with _lock:
            state["stream_running"] = False
        return

    interval = 1.0 / max(fps, 0.1)
    _add_log(f"실시간 스트리밍 시작 - {fps:.1f} FPS")

    try:
        while state["stream_running"]:
            t0 = time.time()

            raw, temp = cam.get_frame(timeout_ms=int(interval * 1000 * 2 + 500))
            if raw is not None:
                jpg = _raw_to_jpeg(raw, temp)
                if jpg:
                    with state["_stream_lock"]:
                        state["stream_frame"] = jpg
                        state["stream_stats"] = {
                            "temp_min":    round(float(temp.min()), 2),
                            "temp_max":    round(float(temp.max()), 2),
                            "temp_mean":   round(float(temp.mean()), 2),
                            "temp_median": round(float(np.median(temp)), 2),
                        }
                    with _lock:
                        state["last_temp"] = temp

            elapsed = time.time() - t0
            sleep_t = interval - elapsed
            if sleep_t > 0:
                time.sleep(sleep_t)
    finally:
        cam.stop_streaming()
        cam.configure_acquisition_mode()   # SingleFrame으로 복원
        with _lock:
            state["stream_running"] = False
            state["stream_frame"] = None
            state["stream_stats"] = None
        _add_log("실시간 스트리밍 종료")


# ─────────────────────────────────────────────
# 자동 촬영 스레드
# ─────────────────────────────────────────────
def _wait_until_next_tick(interval: float, stop_event) -> bool:
    """다음 정각(interval 배수 시각)까지 대기. 중단 시 True 반환."""
    next_tick = (time.time() // interval + 1) * interval
    wait = max(0.1, next_tick - time.time())
    return stop_event.wait(wait)


def _try_reconnect(max_retries: int = 5, retry_interval: float = 30.0) -> bool:
    """카메라 연결 끊김 시 재연결 시도. 성공하면 True 반환."""
    with _lock:
        old_cam = state["camera"]

    if old_cam is not None:
        try:
            old_cam.release()
        except Exception:
            pass

    with _lock:
        state["camera"] = None
        state["connected"] = False

    for attempt in range(1, max_retries + 1):
        if state["_auto_stop"].is_set():
            return False
        _add_log(f"재연결 시도 {attempt}/{max_retries}...")
        try:
            cam = SpinnakerThermalCapture()
            if cam.initialize() and cam.configure():
                with _lock:
                    state["camera"]    = cam
                    state["connected"] = True
                    state["ir_format"] = cam.ir_format_symbolic
                    state["scale"]     = cam.scale_k_per_count
                _add_log(f"재연결 성공 (시도 {attempt}회)")
                return True
            cam.release()
        except Exception as e:
            _add_log(f"재연결 실패: {e}")

        state["_auto_stop"].wait(retry_interval)

    _add_log("재연결 최대 횟수 초과 - 자동 촬영 중단")
    return False


def _auto_capture_thread(interval: float, total: int | None, align: bool):
    state["auto_count"] = 0
    state["_auto_stop"].clear()
    consecutive_failures = 0

    # 정각 기준: 첫 촬영도 다음 정각에 맞춤
    if align:
        next_tick = (time.time() // interval + 1) * interval
        wait_first = max(0.1, next_tick - time.time())
        _add_log(f"정각 기준 대기 중 - {wait_first:.0f}초 후 첫 촬영")
        if state["_auto_stop"].wait(wait_first):
            with _lock:
                state["auto_running"] = False
            _add_log("자동 촬영 종료")
            return

    while state["auto_running"]:
        count = state["auto_count"] + 1
        label = f"auto_{count:04d}"
        result = _do_capture(label)

        if result is None:
            consecutive_failures += 1
            _add_log(f"촬영 실패 연속 {consecutive_failures}회")
            if consecutive_failures >= 3:
                _add_log("연속 실패 - 카메라 재연결 시도")
                if not _try_reconnect():
                    break
                consecutive_failures = 0
        else:
            consecutive_failures = 0
            with _lock:
                state["auto_count"] = count

            if total is not None and count >= total:
                _add_log(f"자동 촬영 완료 - 총 {count}장")
                break

        if align:
            if _wait_until_next_tick(interval, state["_auto_stop"]):
                break
        else:
            if state["_auto_stop"].wait(interval):
                break

    with _lock:
        state["auto_running"] = False
    _add_log("자동 촬영 종료")


# ─────────────────────────────────────────────
# 라우트
# ─────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@app.post("/api/connect")
async def api_connect():
    with _lock:
        if state["connected"]:
            return {"ok": True, "msg": "이미 연결되어 있습니다."}

    cam = SpinnakerThermalCapture()
    try:
        if not cam.initialize():
            return JSONResponse({"ok": False, "msg": "카메라 초기화 실패"}, 500)
        if not cam.configure():
            cam.release()
            return JSONResponse(
                {"ok": False, "msg": "IRFormat을 TemperatureLinear로 설정할 수 없습니다."}, 500
            )
    except Exception as e:
        cam.release()
        _add_log(f"연결 오류: {e}")
        return JSONResponse({"ok": False, "msg": str(e)}, 500)

    with _lock:
        state["camera"] = cam
        state["connected"] = True
        state["ir_format"] = cam.ir_format_symbolic
        state["scale"] = cam.scale_k_per_count

    _add_log(
        f"카메라 연결 - IRFormat={cam.ir_format_symbolic}, "
        f"scale={cam.scale_k_per_count} K/count"
    )
    return {"ok": True, "ir_format": cam.ir_format_symbolic, "scale": cam.scale_k_per_count}


@app.post("/api/disconnect")
async def api_disconnect():
    with _lock:
        if not state["connected"]:
            return {"ok": True, "msg": "이미 연결 해제 상태입니다."}
        state["auto_running"] = False
        state["_auto_stop"].set()
        cam = state["camera"]
        state["camera"] = None
        state["connected"] = False
        state["ir_format"] = None
        state["scale"] = None

    try:
        cam.release()
    except Exception:
        pass

    _add_log("카메라 연결 해제")
    return {"ok": True}


@app.post("/api/capture")
async def api_capture():
    result = _do_capture()
    if result is None:
        return JSONResponse({"ok": False, "msg": "촬영 실패"}, 500)
    return {"ok": True, **result}


@app.post("/api/auto/start")
async def api_auto_start(request: Request):
    body = await request.json()
    interval = float(body.get("interval", 60))
    total_raw = body.get("total")
    total = int(total_raw) if total_raw else None
    align = bool(body.get("align", False))

    with _lock:
        if not state["connected"]:
            return JSONResponse({"ok": False, "msg": "카메라가 연결되지 않았습니다."}, 400)
        if state["auto_running"]:
            return JSONResponse({"ok": False, "msg": "자동 촬영이 이미 실행 중입니다."}, 400)
        state["auto_running"] = True
        state["auto_total"] = total
        state["auto_interval"] = interval

    t = threading.Thread(target=_auto_capture_thread, args=(interval, total, align), daemon=True)
    t.start()

    mode = "정각 기준" if align else "간격 기준"
    _add_log(f"자동 촬영 시작 [{mode}] - 간격={interval}s, 횟수={'무제한' if total is None else total}")
    return {"ok": True, "interval": interval, "total": total, "align": align}


@app.post("/api/auto/stop")
async def api_auto_stop():
    with _lock:
        state["auto_running"] = False
        state["_auto_stop"].set()
    _add_log("자동 촬영 중지 요청")
    return {"ok": True}


@app.get("/api/status")
async def api_status():
    with _lock:
        last = state["last_capture"]
        with state["_stream_lock"]:
            stream_stats = state["stream_stats"]
        return {
            "connected": state["connected"],
            "ir_format": state["ir_format"],
            "scale": state["scale"],
            "auto_running": state["auto_running"],
            "auto_count": state["auto_count"],
            "auto_total": state["auto_total"],
            "auto_interval": state["auto_interval"],
            "stream_running": state["stream_running"],
            "stream_fps": state["stream_fps"],
            "stream_stats": stream_stats,
            "last_timestamp": last["timestamp"] if last else None,
            "last_temp_mean": last["temp_mean"] if last else None,
            "logs": list(state["logs"]),
        }


@app.post("/api/stream/start")
async def api_stream_start(request: Request):
    body = await request.json()
    fps = float(body.get("fps", 2.0))
    fps = max(0.1, min(fps, 30.0))  # 0.1 ~ 30 FPS 범위 제한

    with _lock:
        if not state["connected"]:
            return JSONResponse({"ok": False, "msg": "카메라가 연결되지 않았습니다."}, 400)
        if state["stream_running"]:
            return JSONResponse({"ok": False, "msg": "스트리밍이 이미 실행 중입니다."}, 400)
        if state["auto_running"]:
            return JSONResponse({"ok": False, "msg": "자동 촬영 중에는 스트리밍을 시작할 수 없습니다."}, 400)
        state["stream_running"] = True
        state["stream_fps"] = fps

    t = threading.Thread(target=_stream_thread, args=(fps,), daemon=True)
    t.start()
    _add_log(f"실시간 스트리밍 요청 - {fps:.1f} FPS")
    return {"ok": True, "fps": fps}


@app.post("/api/stream/stop")
async def api_stream_stop():
    with _lock:
        state["stream_running"] = False
    _add_log("스트리밍 중지 요청")
    return {"ok": True}


@app.get("/api/stream/feed")
async def api_stream_feed():
    """MJPEG 실시간 스트리밍 엔드포인트"""
    async def generate():
        while True:
            if not state["stream_running"]:
                break
            with state["_stream_lock"]:
                frame = state["stream_frame"]
            if frame:
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
                )
            await asyncio.sleep(0.04)   # ~25회/초 확인

    return StreamingResponse(
        generate(),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


@app.get("/api/stream/stats")
async def api_stream_stats():
    """스트리밍 중 최신 프레임 온도 통계"""
    with state["_stream_lock"]:
        stats = state["stream_stats"]
    return {"ok": True, "stats": stats}


@app.post("/api/roi")
async def api_roi(request: Request):
    """
    사각형 ROI 온도 통계 계산.
    body: { x, y, w, h }  - 이미지 크기 대비 비율 (0.0 ~ 1.0)
    """
    body = await request.json()
    rx = float(body.get("x", 0))
    ry = float(body.get("y", 0))
    rw = float(body.get("w", 0))
    rh = float(body.get("h", 0))

    with _lock:
        temp: np.ndarray | None = state["last_temp"]

    if temp is None:
        return JSONResponse({"ok": False, "msg": "온도 데이터 없음 - 먼저 촬영하세요"}, 400)

    H, W = temp.shape
    x0 = max(0, int(rx * W))
    y0 = max(0, int(ry * H))
    x1 = min(W, int((rx + rw) * W))
    y1 = min(H, int((ry + rh) * H))

    if x1 - x0 < 2 or y1 - y0 < 2:
        return JSONResponse({"ok": False, "msg": "ROI가 너무 작습니다"}, 400)

    roi = temp[y0:y1, x0:x1]
    stats = {
        "mean":   round(float(roi.mean()), 2),
        "max":    round(float(roi.max()),  2),
        "min":    round(float(roi.min()),  2),
        "median": round(float(np.median(roi)), 2),
        "pixels": int(roi.size),
        "px":  x0, "py":  y0,
        "pw":  x1 - x0, "ph": y1 - y0,
    }
    return {"ok": True, "stats": stats}


@app.post("/api/image/load")
async def api_image_load(request: Request):
    """
    저장된 캡처 이미지의 온도 데이터를 로드합니다.
    body: { "ts": "thermal_20260413_224926" }
    Returns: { ok, img_b64, meta }
    """
    body = await request.json()
    ts = body.get("ts", "")
    if not ts:
        return JSONResponse({"ok": False, "msg": "ts 파라미터 필요"}, 400)

    npy_path      = CAPTURED_DIR / f"{ts}_raw.npy"
    meta_path     = CAPTURED_DIR / f"{ts}_metadata.json"
    colormap_path = CAPTURED_DIR / f"{ts}_colormap.png"

    if not npy_path.exists():
        return JSONResponse({"ok": False, "msg": f"파일 없음: {ts}"}, 404)

    raw = np.load(str(npy_path))

    with open(meta_path, encoding="utf-8") as f:
        meta = json.load(f)

    scale = float(meta.get("scale_k_per_count", 0.01))
    temp  = (raw.astype(np.float64) * scale - 273.15).astype(np.float32)

    with _lock:
        state["last_temp"] = temp

    with open(colormap_path, "rb") as f:
        img_b64 = base64.b64encode(f.read()).decode()

    return {
        "ok":      True,
        "img_b64": img_b64,
        "ts":      ts,
        "meta":    {
            "temp_min": round(float(temp.min()), 2),
            "temp_max": round(float(temp.max()), 2),
            "temp_mean": round(float(temp.mean()), 2),
            "temp_median": round(float(np.median(temp)), 2),
            "shape": list(raw.shape),
        },
    }


@app.get("/api/images")
async def api_images():
    files = sorted(CAPTURED_DIR.glob("*_colormap.png"), reverse=True)[:20]
    items = []
    for f in files:
        ts = f.name.replace("_colormap.png", "")
        items.append({
            "name": f.name,
            "ts":   ts,
            "url":  f"/captured/{f.name}",
            "mtime": datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return {"items": items}


@app.get("/api/download/{ts}")
async def api_download(ts: str):
    """캡처 파일 전체를 ZIP으로 다운로드"""
    files = list(CAPTURED_DIR.glob(f"{ts}*"))
    if not files:
        return JSONResponse({"ok": False, "msg": f"파일 없음: {ts}"}, 404)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            zf.write(f, f.name)
    buf.seek(0)

    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{ts}.zip"'},
    )


# ─────────────────────────────────────────────
# 진입점
# ─────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 50)
    print("  FLIR Thermal Camera - 웹 서버 시작")
    print("  http://localhost:8000")
    print("=" * 50)
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="warning")
