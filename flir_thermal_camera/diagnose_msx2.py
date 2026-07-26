"""
FLIR A70 — ImageMode / VideoSourceSelector 상세 진단
"""
import sys
try:
    import PySpin
except ImportError:
    print("[ERROR] PySpin 없음"); sys.exit(1)


def probe_enum(nm, name):
    try:
        node = PySpin.CEnumerationPtr(nm.GetNode(name))
        r = PySpin.IsReadable(node)
        w = PySpin.IsWritable(node)
        cur = "—"
        entries = []
        if r:
            e = node.GetCurrentEntry()
            if PySpin.IsReadable(e):
                cur = e.GetSymbolic()
            for entry in node.GetEntries():
                ep = PySpin.CEnumEntryPtr(entry)
                if PySpin.IsReadable(ep):
                    entries.append(ep.GetSymbolic())
        return {"readable": r, "writable": w, "current": cur, "entries": entries}
    except Exception as e:
        return None


def probe_float(nm, name):
    try:
        node = PySpin.CFloatPtr(nm.GetNode(name))
        r = PySpin.IsReadable(node)
        w = PySpin.IsWritable(node)
        val = round(node.GetValue(), 4) if r else None
        mn  = round(node.GetMin(), 4)   if r else None
        mx  = round(node.GetMax(), 4)   if r else None
        return {"readable": r, "writable": w, "value": val, "min": mn, "max": mx}
    except Exception:
        return None


print("\n" + "=" * 58)
print("  FLIR A70  ImageMode / VideoSource 상세 진단")
print("=" * 58)

system   = PySpin.System.GetInstance()
cam_list = system.GetCameras()
if cam_list.GetSize() == 0:
    print("[ERROR] 카메라 없음"); cam_list.Clear(); system.ReleaseInstance(); sys.exit(1)

cam = cam_list[0]
cam.Init()
nm  = cam.GetNodeMap()

# ── 1. ImageMode ─────────────────────────────────────
print("\n[1] ImageMode 노드")
info = probe_enum(nm, "ImageMode")
if info:
    r = "O" if info["readable"] else "X"
    w = "O" if info["writable"] else "X"
    print(f"  읽기:{r}  쓰기:{w}  현재값: {info['current']}")
    print(f"  사용 가능한 항목: {info['entries']}")
else:
    print("  노드 없음")

# ── 2. VideoSourceSelector ───────────────────────────
print("\n[2] VideoSourceSelector 노드")
info = probe_enum(nm, "VideoSourceSelector")
if info:
    r = "O" if info["readable"] else "X"
    w = "O" if info["writable"] else "X"
    print(f"  읽기:{r}  쓰기:{w}  현재값: {info['current']}")
    print(f"  사용 가능한 항목: {info['entries']}")
else:
    print("  노드 없음")

# ── 3. Overlay ───────────────────────────────────────
print("\n[3] Overlay 노드")
info = probe_enum(nm, "Overlay")
if info:
    r = "O" if info["readable"] else "X"
    w = "O" if info["writable"] else "X"
    print(f"  읽기:{r}  쓰기:{w}  현재값: {info['current']}")
    print(f"  사용 가능한 항목: {info['entries']}")
else:
    print("  노드 없음")

# ── 4. MSX 관련 Float 노드 ───────────────────────────
print("\n[4] MSX 강도 조절 노드")
for name in ["MSXIntensity", "MSXLevel", "MSXAmount", "OverlayIntensity",
             "MSXEnable", "IRMSXEnable"]:
    fi = probe_float(nm, name)
    if fi:
        print(f"  {name}: 읽기={'O' if fi['readable'] else 'X'}  "
              f"쓰기={'O' if fi['writable'] else 'X'}  "
              f"값={fi['value']}  범위={fi['min']}~{fi['max']}")
    else:
        # bool 시도
        try:
            node = PySpin.CBooleanPtr(nm.GetNode(name))
            if PySpin.IsReadable(node):
                print(f"  {name}: (bool)  값={node.GetValue()}  "
                      f"쓰기={'O' if PySpin.IsWritable(node) else 'X'}")
        except Exception:
            pass

# ── 5. 실제 전환 테스트 ──────────────────────────────
print("\n[5] VideoSourceSelector → Visual 전환 테스트")
try:
    node = PySpin.CEnumerationPtr(nm.GetNode("VideoSourceSelector"))
    if PySpin.IsWritable(node):
        entry = PySpin.CEnumEntryPtr(node.GetEntryByName("Visual"))
        if PySpin.IsReadable(entry):
            node.SetIntValue(entry.GetValue())
            cur = node.GetCurrentEntry()
            print(f"  전환 성공  현재값: {cur.GetSymbolic() if PySpin.IsReadable(cur) else '?'}")

            # 다시 IR로 복원
            entry_ir = PySpin.CEnumEntryPtr(node.GetEntryByName("IR"))
            if PySpin.IsReadable(entry_ir):
                node.SetIntValue(entry_ir.GetValue())
                print(f"  IR 복원 완료")
        else:
            print("  Visual 항목 없음")
    else:
        print("  쓰기 불가")
except Exception as e:
    print(f"  오류: {e}")

print("\n" + "=" * 58)

cam.DeInit()
del cam
cam_list.Clear()
system.ReleaseInstance()
