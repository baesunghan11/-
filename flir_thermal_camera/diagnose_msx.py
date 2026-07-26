"""
FLIR A70 — MSX / 가시광 기능 지원 여부 진단
"""
import sys

try:
    import PySpin
except ImportError:
    print("[ERROR] PySpin 없음")
    sys.exit(1)

# MSX 및 가시광 관련 후보 노드 목록
MSX_NODES = [
    # MSX 합성
    "IRMSXEnable",
    "MSXEnable",
    "MSXIntensity",
    "MSXThreshold",
    "IRMSXIntensity",
    # 가시광 소스
    "VisualSourceDevice",
    "VideoSourceEnable",
    "VisibleCameraEnable",
    "OpticalCamera",
    # 이미지 소스 선택
    "SourceSelector",
    "ImageSelector",
    "ComponentSelector",
    "ComponentEnable",
    # 픽처인픽처 / 멀티스트림
    "PictureInPicture",
    "MultiStreamEnable",
    "StreamSelector",
    # 디지털 줌 / 융합
    "FusionMode",
    "DigitalZoom",
    "OverlayMode",
    # 가시광 채널 관련
    "RGBStreamEnable",
    "VisibleStreamFormat",
    "CameraSelector",
    # FLIR 전용
    "FLIRImageSystem",
    "FLIRMSXMode",
    "PaletteSelector",
]


def probe(nodemap, name):
    try:
        node = nodemap.GetNode(name)
        if node is None:
            return None
        readable = PySpin.IsReadable(node)
        writable = PySpin.IsWritable(node)
        t = node.GetPrincipalInterfaceType()

        value = None
        if readable:
            try:
                if t == PySpin.intfIFloat:
                    value = round(PySpin.CFloatPtr(node).GetValue(), 4)
                elif t == PySpin.intfIInteger:
                    value = PySpin.CIntegerPtr(node).GetValue()
                elif t == PySpin.intfIBoolean:
                    value = PySpin.CBooleanPtr(node).GetValue()
                elif t == PySpin.intfIEnumeration:
                    e = PySpin.CEnumerationPtr(node).GetCurrentEntry()
                    value = e.GetSymbolic() if PySpin.IsReadable(e) else "?"
                elif t == PySpin.intfIString:
                    value = PySpin.CStringPtr(node).GetValue()
            except Exception:
                value = "(읽기 오류)"
        return {"readable": readable, "writable": writable, "value": value}
    except Exception:
        return None


print("\n" + "=" * 58)
print("  FLIR A70  MSX / 가시광 기능 진단")
print("=" * 58)

system   = PySpin.System.GetInstance()
cam_list = system.GetCameras()

if cam_list.GetSize() == 0:
    print("[ERROR] 카메라 없음")
    cam_list.Clear()
    system.ReleaseInstance()
    sys.exit(1)

cam     = cam_list[0]
cam.Init()
nm      = cam.GetNodeMap()

# 장치 정보
try:
    tl = cam.GetTLDeviceNodeMap()
    for f in ("DeviceModelName", "DeviceSerialNumber", "DeviceFirmwareVersion"):
        n = PySpin.CStringPtr(tl.GetNode(f))
        if PySpin.IsReadable(n):
            print(f"  {f}: {n.GetValue()}")
except Exception:
    pass

print()
print(f"  {'노드명':<36} {'읽기':>4} {'쓰기':>4}  현재값")
print("-" * 58)

found_any = False
for name in MSX_NODES:
    info = probe(nm, name)
    if info is None:
        continue          # 노드 없음 → 출력 생략
    found_any = True
    r = "O" if info["readable"] else "X"
    w = "O" if info["writable"] else "X"
    v = str(info["value"]) if info["value"] is not None else "—"
    print(f"  {name:<36} {r:>4} {w:>4}  {v}")

if not found_any:
    print("  MSX / 가시광 관련 노드를 찾을 수 없습니다.")

# 전체 노드 덤프 (MSX 키워드 포함 항목만)
print()
print("-" * 58)
print("  전체 노드맵에서 MSX/Visible/Visual 키워드 검색")
print("-" * 58)
keywords = ("msx", "visual", "visible", "rgb", "optical", "fusion",
            "overlay", "stream", "source", "palette", "picture")
try:
    node_list = nm.GetNodes()
    keyword_found = []
    for node in node_list:
        try:
            n_name = node.GetName().lower()
            if any(k in n_name for k in keywords):
                keyword_found.append(node.GetName())
        except Exception:
            continue

    if keyword_found:
        for n_name in sorted(keyword_found):
            info = probe(nm, n_name)
            if info:
                r = "O" if info["readable"] else "X"
                w = "O" if info["writable"] else "X"
                v = str(info["value"]) if info["value"] is not None else "—"
                print(f"  {n_name:<36} {r:>4} {w:>4}  {v}")
    else:
        print("  키워드 매칭 노드 없음")
except Exception as e:
    print(f"  노드 덤프 실패: {e}")

print()
print("=" * 58)
print("  결론")
print("=" * 58)
if found_any or keyword_found:
    print("  → MSX 또는 가시광 관련 노드가 존재합니다.")
    print("    위 목록에서 Enable/Mode 노드의 쓰기 여부 확인 필요.")
else:
    print("  → MSX / 가시광 관련 노드 없음")
    print("    이 모델은 열화상 전용입니다.")
    print("    가시광 촬영을 원하면 외부 카메라 연결이 필요합니다.")
print("=" * 58 + "\n")

cam.DeInit()
del cam
cam_list.Clear()
system.ReleaseInstance()
