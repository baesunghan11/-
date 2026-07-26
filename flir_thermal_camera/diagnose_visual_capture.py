"""
FLIR A70 — 실화상(Visual) 순차 촬영 단계별 진단
"""
import sys
try:
    import PySpin
except ImportError:
    print("[ERROR] PySpin 없음"); sys.exit(1)

import numpy as np
import cv2
from pathlib import Path


def set_node_enum(nodemap, name, value):
    try:
        node = PySpin.CEnumerationPtr(nodemap.GetNode(name))
        r = PySpin.IsReadable(node)
        w = PySpin.IsWritable(node)
        print(f"  {name}: readable={r}, writable={w}")
        if not (r and w):
            return False
        entry = PySpin.CEnumEntryPtr(node.GetEntryByName(value))
        if not PySpin.IsReadable(entry):
            print(f"  → '{value}' 항목 없음")
            return False
        node.SetIntValue(entry.GetValue())
        cur = node.GetCurrentEntry()
        print(f"  → 설정 성공: {cur.GetSymbolic() if PySpin.IsReadable(cur) else '?'}")
        return True
    except Exception as e:
        print(f"  → 예외: {e}")
        return False


def get_node_enum(nodemap, name):
    try:
        node = PySpin.CEnumerationPtr(nodemap.GetNode(name))
        if PySpin.IsReadable(node):
            cur = node.GetCurrentEntry()
            return cur.GetSymbolic() if PySpin.IsReadable(cur) else "?"
    except Exception:
        pass
    return None


def list_enum_entries(nodemap, name):
    try:
        node = PySpin.CEnumerationPtr(nodemap.GetNode(name))
        if PySpin.IsReadable(node):
            return [PySpin.CEnumEntryPtr(e).GetSymbolic()
                    for e in node.GetEntries()
                    if PySpin.IsReadable(PySpin.CEnumEntryPtr(e))]
    except Exception:
        pass
    return []


print("\n" + "=" * 60)
print("  FLIR A70  실화상 순차 촬영 진단")
print("=" * 60)

system = PySpin.System.GetInstance()
cl = system.GetCameras()
if cl.GetSize() == 0:
    print("[ERROR] 카메라 없음"); cl.Clear(); system.ReleaseInstance(); sys.exit(1)

cam = cl[0]
cam.Init()
nm = cam.GetNodeMap()

# ── 0. 초기 상태 확인 ──────────────────────────────────
print("\n[0] 초기 상태")
print(f"  VideoSourceSelector : {get_node_enum(nm, 'VideoSourceSelector')}")
print(f"  PixelFormat         : {get_node_enum(nm, 'PixelFormat')}")
print(f"  AcquisitionMode     : {get_node_enum(nm, 'AcquisitionMode')}")
print(f"  PixelFormat 항목    : {list_enum_entries(nm, 'PixelFormat')}")

# ── 1. IRFormat → TemperatureLinear 설정 ──────────────
print("\n[1] IRFormat → TemperatureLinear10mK")
for cand in ["TemperatureLinear10mK", "TemperatureLinear100mK", "TemperatureLinear"]:
    ok = set_node_enum(nm, "IRFormat", cand)
    if ok:
        break

# ── 2. PixelFormat → Mono16 ────────────────────────────
print("\n[2] PixelFormat → Mono16")
set_node_enum(nm, "PixelFormat", "Mono16")

# ── 3. AcquisitionMode → SingleFrame ─────────────────
print("\n[3] AcquisitionMode → SingleFrame")
set_node_enum(nm, "AcquisitionMode", "SingleFrame")

# ── 4. 열화상 캡처 ──────────────────────────────────
print("\n[4] 열화상 캡처")
try:
    cam.BeginAcquisition()
    img = cam.GetNextImage(5000)
    if img.IsIncomplete():
        print(f"  불완전 이미지: {PySpin.Image_GetImageStatusDescription(img.GetImageStatus())}")
        img.Release()
        cam.EndAcquisition()
    else:
        w, h = img.GetWidth(), img.GetHeight()
        pf = img.GetPixelFormatName()
        raw = img.GetNDArray().copy()
        img.Release()
        cam.EndAcquisition()
        print(f"  성공: {w}x{h}, pf={pf}, raw min={raw.min()}, max={raw.max()}")
except Exception as e:
    print(f"  실패: {e}")
    try: cam.EndAcquisition()
    except: pass

# ── 5. VideoSourceSelector → Visual ──────────────────
print("\n[5] VideoSourceSelector → Visual 전환")
ok = set_node_enum(nm, "VideoSourceSelector", "Visual")

# ── 6. Visual 전환 후 PixelFormat 상태 확인 ──────────
print("\n[6] Visual 전환 후 PixelFormat 상태")
print(f"  현재 PixelFormat : {get_node_enum(nm, 'PixelFormat')}")
print(f"  사용 가능 항목   : {list_enum_entries(nm, 'PixelFormat')}")

# ── 7. Visual용 PixelFormat 설정 시도 ────────────────
print("\n[7] Visual용 PixelFormat 설정 시도")
visual_pf_set = None
for cand in ["RGB8", "BGR8", "BayerRG8", "BayerBG8", "BayerGB8", "BayerGR8", "Mono8"]:
    ok = set_node_enum(nm, "PixelFormat", cand)
    if ok:
        visual_pf_set = cand
        break

if visual_pf_set is None:
    print("  모든 후보 실패 — 현재 포맷으로 진행")
    visual_pf_set = get_node_enum(nm, "PixelFormat")
    print(f"  현재 포맷: {visual_pf_set}")

# ── 8. 실화상 캡처 ──────────────────────────────────
print("\n[8] 실화상 캡처")
try:
    cam.BeginAcquisition()
    img = cam.GetNextImage(5000)
    if img.IsIncomplete():
        print(f"  불완전 이미지: {PySpin.Image_GetImageStatusDescription(img.GetImageStatus())}")
        img.Release()
        cam.EndAcquisition()
    else:
        w, h = img.GetWidth(), img.GetHeight()
        pf = img.GetPixelFormatName()
        raw = img.GetNDArray().copy()
        img.Release()
        cam.EndAcquisition()
        print(f"  성공: {w}x{h}, pf={pf}, dtype={raw.dtype}, shape={raw.shape}")

        # BGR 변환 테스트
        pf_lower = pf.lower()
        if "bayer" in pf_lower:
            bayer_code = {
                "bayerbg": cv2.COLOR_BAYER_BG2BGR,
                "bayergb": cv2.COLOR_BAYER_GB2BGR,
                "bayerrg": cv2.COLOR_BAYER_RG2BGR,
                "bayergr": cv2.COLOR_BAYER_GR2BGR,
            }.get(pf_lower[:7], cv2.COLOR_BAYER_RG2BGR)
            bgr = cv2.cvtColor(raw, bayer_code)
        elif "rgb8" in pf_lower:
            bgr = cv2.cvtColor(raw, cv2.COLOR_RGB2BGR)
        elif raw.ndim == 2:
            bgr = cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR)
        else:
            bgr = raw.copy()

        # 파일로 저장
        out = Path(__file__).parent / "visual_test.png"
        ok2, buf = cv2.imencode(".png", bgr)
        if ok2:
            out.write_bytes(buf.tobytes())
            print(f"  저장: {out}")
        else:
            print("  PNG 인코딩 실패")

except Exception as e:
    print(f"  실패: {e}")
    try: cam.EndAcquisition()
    except: pass

# ── 9. IR 복원 ───────────────────────────────────────
print("\n[9] VideoSourceSelector → IR 복원")
set_node_enum(nm, "VideoSourceSelector", "IR")
set_node_enum(nm, "PixelFormat", "Mono16")

print("\n" + "=" * 60)

cam.DeInit()
del cam
cl.Clear()
system.ReleaseInstance()
