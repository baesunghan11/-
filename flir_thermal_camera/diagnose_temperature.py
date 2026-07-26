"""
FLIR A70 온도 진단 캡처 스크립트
- IRFormat 설정 전후 상태 확인
- 실제 raw 값 확인
- 여러 변환 공식 동시 비교
"""
import sys
import numpy as np

try:
    import PySpin
except ImportError:
    print("[ERROR] PySpin 없음")
    sys.exit(1)


def read_enum(nodemap, name):
    try:
        node = PySpin.CEnumerationPtr(nodemap.GetNode(name))
        if PySpin.IsReadable(node):
            entry = node.GetCurrentEntry()
            if PySpin.IsReadable(entry):
                return entry.GetSymbolic()
    except Exception:
        pass
    return "읽기실패"


def set_enum(nodemap, node_name, entry_name):
    try:
        node = PySpin.CEnumerationPtr(nodemap.GetNode(node_name))
        if not (PySpin.IsReadable(node) and PySpin.IsWritable(node)):
            return False, "노드 읽기/쓰기 불가"
        entry = PySpin.CEnumEntryPtr(node.GetEntryByName(entry_name))
        if not PySpin.IsReadable(entry):
            return False, f"{entry_name} 항목 없음"
        node.SetIntValue(entry.GetValue())
        return True, "OK"
    except Exception as e:
        return False, str(e)


def read_float(nodemap, name):
    try:
        node = nodemap.GetNode(name)
        if PySpin.IsReadable(node):
            return round(PySpin.CFloatPtr(node).GetValue(), 5)
    except Exception:
        pass
    return None


print("\n" + "=" * 60)
print("  FLIR A70 온도 진단 캡처")
print("=" * 60)

system   = PySpin.System.GetInstance()
cam_list = system.GetCameras()

if cam_list.GetSize() == 0:
    print("[ERROR] 카메라 없음")
    cam_list.Clear()
    system.ReleaseInstance()
    sys.exit(1)

cam     = cam_list[0]
cam.Init()
nodemap = cam.GetNodeMap()

# ── 1. 연결 직후 현재 상태 ────────────────────────────
print("\n[1] 연결 직후 카메라 상태")
print(f"  IRFormat   : {read_enum(nodemap, 'IRFormat')}")
print(f"  PixelFormat: {read_enum(nodemap, 'PixelFormat')}")
print(f"  ObjectEmissivity      : {read_float(nodemap, 'ObjectEmissivity')}")
print(f"  ReflectedTemperature  : {read_float(nodemap, 'ReflectedTemperature')} K")
print(f"  AtmosphericTemperature: {read_float(nodemap, 'AtmosphericTemperature')}")
print(f"  ObjectDistance        : {read_float(nodemap, 'ObjectDistance')} m")
print(f"  RelativeHumidity      : {read_float(nodemap, 'RelativeHumidity')}")

# ── 2. TemperatureLinear 강제 설정 ───────────────────
print("\n[2] IRFormat 강제 설정 시도")
for candidate in ["TemperatureLinear10mK", "TemperatureLinear100mK", "TemperatureLinear"]:
    ok, msg = set_enum(nodemap, "IRFormat", candidate)
    print(f"  {candidate}: {'성공' if ok else '실패 -> ' + msg}")
    if ok:
        chosen = candidate
        break
else:
    print("[ERROR] TemperatureLinear 설정 실패 — Radiometric 그대로")
    chosen = "Radiometric"

print(f"\n  설정 후 IRFormat: {read_enum(nodemap, 'IRFormat')}")

# ── 3. PixelFormat Mono16 설정 ───────────────────────
ok, msg = set_enum(nodemap, "PixelFormat", "Mono16")
print(f"  PixelFormat Mono16: {'성공' if ok else '실패 -> ' + msg}")
print(f"  설정 후 PixelFormat: {read_enum(nodemap, 'PixelFormat')}")

# ── 4. AcquisitionMode SingleFrame ──────────────────
set_enum(nodemap, "AcquisitionMode", "SingleFrame")

# ── 5. 실제 캡처 ──────────────────────────────────────
print("\n[3] 캡처 시작 ...")
cam.BeginAcquisition()
img = cam.GetNextImage(5000)

if img.IsIncomplete():
    print(f"[ERROR] 불완전한 이미지: {img.GetImageStatus()}")
    img.Release()
    cam.EndAcquisition()
else:
    w   = img.GetWidth()
    h   = img.GetHeight()
    bpp = img.GetBitsPerPixel()
    pf  = img.GetPixelFormatName()
    raw = img.GetNDArray().copy()
    img.Release()
    cam.EndAcquisition()

    print(f"  해상도     : {w} x {h}")
    print(f"  PixelFormat: {pf}  ({bpp} bpp)")
    print(f"  raw dtype  : {raw.dtype}")

    print(f"\n[4] Raw 값 통계")
    print(f"  min    = {raw.min()}")
    print(f"  max    = {raw.max()}")
    print(f"  mean   = {raw.mean():.1f}")
    print(f"  median = {int(np.median(raw))}")

    print(f"\n[5] 각 변환 공식 비교 (실제 온도는 실내 약 20°C 예상)")
    formulas = [
        ("TemperatureLinear10mK  (×0.01 - 273.15)", 0.01,  273.15),
        ("TemperatureLinear100mK (×0.1  - 273.15)", 0.1,   273.15),
        ("구버전 공식           (/100  - 273.15)", 0.01,  273.15),  # 같음
        ("단순 켈빈 (/100)",                       0.01,  0.0),
    ]

    for label, scale, offset in formulas:
        t = raw.astype(np.float64) * scale - offset
        print(f"\n  [{label}]")
        print(f"    min={t.min():.2f}°C  max={t.max():.2f}°C  "
              f"mean={t.mean():.2f}°C  median={np.median(t):.2f}°C")

    # ── 정답 역산: 실내 20도 가정시 scale은 얼마여야 하나
    expected_c   = 20.0
    expected_k   = expected_c + 273.15
    median_raw   = float(np.median(raw))
    scale_needed = expected_k / median_raw if median_raw != 0 else 0
    print(f"\n[6] 역산: 중앙값 raw={int(median_raw)} 가 20°C 가 되려면")
    print(f"  필요한 scale = {scale_needed:.6f} K/count")
    print(f"  (참고: 10mK=0.01, 100mK=0.1)")

    print(f"\n[7] 현재 코드가 적용하는 scale 검증")
    if "10mK" in chosen:
        code_scale = 0.01
    elif "100mK" in chosen:
        code_scale = 0.1
    else:
        code_scale = 0.1
    print(f"  chosen IRFormat = {chosen}  →  scale = {code_scale}")
    t_code = raw.astype(np.float64) * code_scale - 273.15
    print(f"  결과: mean={t_code.mean():.2f}°C  median={np.median(t_code):.2f}°C")
    if np.median(t_code) < -10:
        print("  ** 온도가 너무 낮음 → scale 또는 IRFormat 문제 가능성 **")
    else:
        print("  ** 정상 범위 **")

cam.DeInit()
del cam
cam_list.Clear()
system.ReleaseInstance()

print("\n" + "=" * 60)
