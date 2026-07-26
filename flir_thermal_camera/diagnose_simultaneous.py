"""
FLIR A70 — 동시 촬영(Multi-part / Multi-component) 지원 여부 진단
"""
import sys
try:
    import PySpin
except ImportError:
    print("[ERROR] PySpin 없음"); sys.exit(1)


def probe(nm, name, ptr_type=None):
    try:
        node = nm.GetNode(name)
        if node is None: return None
        r = PySpin.IsReadable(node)
        w = PySpin.IsWritable(node)
        t = node.GetPrincipalInterfaceType()
        val = None
        if r:
            try:
                if t == PySpin.intfIFloat:
                    val = round(PySpin.CFloatPtr(node).GetValue(), 4)
                elif t == PySpin.intfIInteger:
                    val = PySpin.CIntegerPtr(node).GetValue()
                elif t == PySpin.intfIBoolean:
                    val = PySpin.CBooleanPtr(node).GetValue()
                elif t == PySpin.intfIEnumeration:
                    e = PySpin.CEnumerationPtr(node).GetCurrentEntry()
                    val = e.GetSymbolic() if PySpin.IsReadable(e) else "?"
                elif t == PySpin.intfIString:
                    val = PySpin.CStringPtr(node).GetValue()
            except: val = "(읽기 오류)"
        return {"r": r, "w": w, "val": val}
    except: return None


def show(label, name, info):
    if info is None:
        print(f"  {label:<40} 노드 없음")
    else:
        r = "O" if info["r"] else "X"
        w = "O" if info["w"] else "X"
        print(f"  {label:<40} 읽기:{r}  쓰기:{w}  값={info['val']}")


print("\n" + "=" * 62)
print("  FLIR A70  동시 촬영 지원 여부 진단")
print("=" * 62)

system = PySpin.System.GetInstance()
cl     = system.GetCameras()
if cl.GetSize() == 0:
    print("[ERROR] 카메라 없음"); cl.Clear(); system.ReleaseInstance(); sys.exit(1)

cam = cl[0]; cam.Init(); nm = cam.GetNodeMap()

# ── 1. 스트림 채널 수 ─────────────────────────────────────
print("\n[1] 스트림 채널 수 — 핵심 제약")
for n in ("DeviceStreamChannelCount", "GevStreamChannelCount",
          "GevStreamChannelCountReg", "U3VNumberOfStreamChannels"):
    show(n, n, probe(nm, n))

# ── 2. Multi-part / Multi-component 지원 ─────────────────
print("\n[2] Multi-part 스트리밍 (GigE Vision 2.0)")
for n in ("DeviceMultiPartSupported", "PayloadType",
          "ComponentSelector", "ComponentEnable",
          "Scan3dCoordinateSelector", "RegionSelector"):
    show(n, n, probe(nm, n))

# ── 3. ImageMode 노드 (IR / Visual / MSX 단일 출력 전환) ──
print("\n[3] ImageMode — 출력 이미지 종류 선택")
info = probe(nm, "ImageMode")
show("ImageMode", "ImageMode", info)
if info and info["r"]:
    try:
        node = PySpin.CEnumerationPtr(nm.GetNode("ImageMode"))
        entries = [PySpin.CEnumEntryPtr(e).GetSymbolic()
                   for e in node.GetEntries()
                   if PySpin.IsReadable(PySpin.CEnumEntryPtr(e))]
        print(f"  {'  사용 가능한 항목':<40} {entries}")
    except: pass

# ── 4. Chunk(청크) 데이터 지원 ───────────────────────────
print("\n[4] Chunk 데이터 (한 패킷에 여러 데이터 포함)")
for n in ("ChunkModeActive", "ChunkSelector", "ChunkEnable",
          "ChunkDataControl"):
    show(n, n, probe(nm, n))

# ── 5. 결론 ──────────────────────────────────────────────
print("\n" + "=" * 62)
print("  판정")
print("=" * 62)

stream_ch  = probe(nm, "DeviceStreamChannelCount")
multipart  = probe(nm, "DeviceMultiPartSupported")
comp_sel   = probe(nm, "ComponentSelector")
img_mode   = probe(nm, "ImageMode")

if multipart and multipart["val"] is True:
    print("  [A] Multi-part 스트리밍 지원 → IR + Visual 동시 수신 가능")
elif comp_sel and comp_sel["r"]:
    print("  [B] ComponentSelector 존재 → 멀티 컴포넌트 수신 가능성 있음")
elif stream_ch and isinstance(stream_ch["val"], int) and stream_ch["val"] >= 2:
    print("  [C] 스트림 채널 2개 이상 → 별도 포트로 동시 수신 가능성 있음")
elif img_mode and img_mode["w"]:
    print("  [D] ImageMode 쓰기 가능 → MSX/Visual 전환은 가능하나 동시 수신 불가")
    print("      → 동시 촬영 불가. 순차 촬영 (현재 방식) 이 최선.")
else:
    print("  [E] 스트림 채널 1개, Multi-part 미지원")
    print("      → 동시 촬영 불가. 순차 촬영 (현재 방식) 이 최선.")

print("=" * 62 + "\n")

cam.DeInit(); del cam; cl.Clear(); system.ReleaseInstance()
