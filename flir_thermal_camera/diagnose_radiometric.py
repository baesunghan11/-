"""
FLIR A70 — Radiometric 파라미터 진단 스크립트
카메라에 연결하여 각 노드의 존재 여부, 읽기/쓰기 가능 여부, 현재값을 출력합니다.
"""

import sys

try:
    import PySpin
except ImportError:
    print("[ERROR] PySpin을 찾을 수 없습니다. Spinnaker SDK가 설치되어 있는지 확인하세요.")
    sys.exit(1)

# 진단할 노드 목록 (후보 이름 복수 지정 — 펌웨어 버전마다 이름이 다를 수 있음)
RADIOMETRIC_NODES = [
    {
        "label": "방사율 (Emissivity)",
        "candidates": ["ObjectEmissivity", "Emissivity", "IREmissivity"],
        "unit": "(0.0 ~ 1.0)",
    },
    {
        "label": "반사 온도 (Reflected Temperature)",
        "candidates": ["ReflectedTemperature", "ReflectedApparentTemperature",
                       "ReflectTemperature", "TRefl"],
        "unit": "K  (°C = K - 273.15)",
    },
    {
        "label": "대기 온도 (Atmospheric Temperature)",
        "candidates": ["AtmosphericTemperature", "AtmosTemp", "TAtm"],
        "unit": "K",
    },
    {
        "label": "측정 거리 (Object Distance)",
        "candidates": ["ObjectDistance", "Distance", "IRObjectDistance"],
        "unit": "m",
    },
    {
        "label": "상대 습도 (Relative Humidity)",
        "candidates": ["RelativeHumidity", "Humidity", "IRHumidity"],
        "unit": "%",
    },
    {
        "label": "외부 광학계 투과율 (Ext Optics Transmission)",
        "candidates": ["ExtOpticsTransmission", "ExtOpticsTransm"],
        "unit": "(0.0 ~ 1.0)",
    },
    {
        "label": "외부 광학계 온도 (Ext Optics Temperature)",
        "candidates": ["ExtOpticsTemperature", "ExtOpticsTemp"],
        "unit": "K",
    },
    {
        "label": "현재 IRFormat",
        "candidates": ["IRFormat"],
        "unit": "(열거형)",
    },
    {
        "label": "현재 PixelFormat",
        "candidates": ["PixelFormat"],
        "unit": "(열거형)",
    },
]


def probe_node(nodemap, candidate_names: list) -> dict:
    """후보 이름을 순서대로 시도하여 노드 정보를 반환합니다."""
    for name in candidate_names:
        try:
            node = nodemap.GetNode(name)
            if node is None:
                continue

            readable  = PySpin.IsReadable(node)
            writable  = PySpin.IsWritable(node)
            node_type = node.GetPrincipalInterfaceType()

            value = None
            if readable:
                try:
                    if node_type == PySpin.intfIFloat:
                        value = round(PySpin.CFloatPtr(node).GetValue(), 5)
                    elif node_type == PySpin.intfIInteger:
                        value = PySpin.CIntegerPtr(node).GetValue()
                    elif node_type == PySpin.intfIBoolean:
                        value = PySpin.CBooleanPtr(node).GetValue()
                    elif node_type == PySpin.intfIEnumeration:
                        enum_node = PySpin.CEnumerationPtr(node)
                        entry = enum_node.GetCurrentEntry()
                        if PySpin.IsReadable(entry):
                            value = entry.GetSymbolic()
                    elif node_type == PySpin.intfIString:
                        value = PySpin.CStringPtr(node).GetValue()
                except Exception:
                    value = "(읽기 오류)"

            return {
                "found":    True,
                "name":     name,
                "readable": readable,
                "writable": writable,
                "value":    value,
            }

        except PySpin.SpinnakerException:
            continue
        except Exception:
            continue

    return {"found": False}


def run_diagnostic():
    print("\n" + "=" * 60)
    print("  FLIR A70  Radiometric 파라미터 진단")
    print("=" * 60)

    # ── 시스템 초기화 ──
    system = PySpin.System.GetInstance()
    version = system.GetLibraryVersion()
    print(f"\nSpinnaker SDK: {version.major}.{version.minor}.{version.type}.{version.build}")

    cam_list = system.GetCameras()
    n = cam_list.GetSize()

    if n == 0:
        print("\n[ERROR] 연결된 카메라가 없습니다.")
        cam_list.Clear()
        system.ReleaseInstance()
        return

    print(f"발견된 카메라: {n}대  →  첫 번째 카메라 사용\n")

    cam = cam_list[0]
    cam.Init()
    nodemap = cam.GetNodeMap()

    # ── 장치 기본 정보 ──
    try:
        tl = cam.GetTLDeviceNodeMap()
        for field in ("DeviceModelName", "DeviceSerialNumber", "DeviceFirmwareVersion"):
            n_node = PySpin.CStringPtr(tl.GetNode(field))
            if PySpin.IsReadable(n_node):
                print(f"  {field}: {n_node.GetValue()}")
    except Exception:
        pass

    # ── Radiometric 노드 진단 ──
    print("\n" + "-" * 60)
    print("  노드 진단 결과")
    print("-" * 60)
    print(f"  {'파라미터':<38} {'노드명':<32} {'읽기':>4} {'쓰기':>4}  현재값")
    print("-" * 60)

    results = {}
    for item in RADIOMETRIC_NODES:
        info = probe_node(nodemap, item["candidates"])
        results[item["label"]] = info

        if info["found"]:
            r = "O" if info["readable"] else "X"
            w = "O" if info["writable"] else "X"
            val_str = str(info["value"]) if info["value"] is not None else "—"
            # °C 병기 (K 단위 노드)
            if info["readable"] and "K" in item["unit"] and isinstance(info["value"], float):
                val_str += f"  ({info['value'] - 273.15:.2f} °C)"
            print(f"  {item['label']:<38} {info['name']:<32} {r:>4} {w:>4}  {val_str}")
        else:
            tried = ", ".join(item["candidates"])
            print(f"  {item['label']:<38} {'(노드 없음)':<32} {'—':>4} {'—':>4}  시도={tried}")

    # ── 쓰기 가능 여부 요약 ──
    print("\n" + "-" * 60)
    print("  요약: 웹 UI에서 변경 가능한 파라미터")
    print("-" * 60)
    writable_count = 0
    for item in RADIOMETRIC_NODES[:5]:   # 핵심 5개만
        info = results[item["label"]]
        if info["found"] and info["writable"]:
            print(f"  [O]  {item['label']}  ({info['name']})  {item['unit']}")
            writable_count += 1
        elif info["found"] and info["readable"]:
            print(f"  [R]  {item['label']}  ({info['name']})  -> 읽기만 가능")
        else:
            print(f"  [X]  {item['label']}  -> 노드 없음 또는 접근 불가")

    print("-" * 60)
    if writable_count > 0:
        print(f"  → 코드로 변경 가능한 파라미터: {writable_count}개")
    else:
        print("  → 코드로 변경 가능한 파라미터 없음 (카메라 설정 UI 사용 필요)")
    print("=" * 60 + "\n")

    # ── 정리 ──
    cam.DeInit()
    del cam
    cam_list.Clear()
    system.ReleaseInstance()


if __name__ == "__main__":
    run_diagnostic()
