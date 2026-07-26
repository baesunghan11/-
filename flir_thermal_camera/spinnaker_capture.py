"""
FLIR A70 + Spinnaker SDK(PySpin) 열화상 온도 측정 프로그램

핵심 동작:
  1) IRFormat 노드를 TemperatureLinear(10mK/100mK)로 강제 설정
  2) PixelFormat을 Mono16 으로 설정
  3) 16-bit raw 프레임에서만 온도 계산 (8-bit 정규화 사용 금지)
  4) IRFormat이 TemperatureLinear가 아니면 capture 를 실패 처리

온도 변환 스케일 (FLIR 문서 기준):
  - TemperatureLinear10mK  : T(°C) = raw × 0.01  - 273.15
  - TemperatureLinear100mK : T(°C) = raw × 0.1   - 273.15
"""

import PySpin
import numpy as np
import cv2
from datetime import datetime
from pathlib import Path
import json
import sys

# ---------------------------------------------------------------------------
# 상수
# ---------------------------------------------------------------------------
# IRFormat 우선순위: 10mK → 100mK → TemperatureLinear(일반)
_IR_FORMAT_CANDIDATES = [
    "TemperatureLinear10mK",
    "TemperatureLinear100mK",
    "TemperatureLinear",
]

# IRFormat symbolic → 스케일(K per count)
_SCALE_MAP = {
    "TemperatureLinear10mK":  0.01,   # 10 mK = 0.01 K
    "TemperatureLinear100mK": 0.1,    # 100 mK = 0.1 K
    "TemperatureLinear":      0.1,    # 기본값 100 mK로 취급
}

_KELVIN_OFFSET = 273.15

# PixelFormat 우선순위
_PIXEL_FORMAT_CANDIDATES = [
    "Mono16",
    "Mono14",
]


def _log(msg: str):
    """디버그 로그 출력"""
    print(f"[DEBUG] {msg}")


# ═══════════════════════════════════════════════════════════════════════════
class SpinnakerThermalCapture:
    """FLIR Spinnaker SDK 기반 열화상 카메라 촬영 클래스"""

    def __init__(self):
        self.system = None
        self.cam_list = None
        self.camera = None
        self.nodemap = None
        self.is_initialized = False

        # configure_ir_format() 에서 확정
        self.ir_format_symbolic = None   # 예: "TemperatureLinear10mK"
        self.scale_k_per_count = None    # 예: 0.01

        # 스트리밍 상태
        self._streaming = False

    # ------------------------------------------------------------------
    # 초기화 / 해제
    # ------------------------------------------------------------------
    def initialize(self) -> bool:
        """시스템 및 카메라를 초기화합니다."""
        try:
            self.system = PySpin.System.GetInstance()
            version = self.system.GetLibraryVersion()
            _log(f"Spinnaker 라이브러리 버전: "
                 f"{version.major}.{version.minor}.{version.type}.{version.build}")

            self.cam_list = self.system.GetCameras()
            num_cameras = self.cam_list.GetSize()
            if num_cameras == 0:
                print("[ERROR] 연결된 카메라가 없습니다.")
                self.cam_list.Clear()
                self.system.ReleaseInstance()
                return False

            _log(f"발견된 카메라 수: {num_cameras}")

            self.camera = self.cam_list[0]
            self.camera.Init()
            self.nodemap = self.camera.GetNodeMap()

            self._print_device_info()
            self.is_initialized = True
            return True

        except PySpin.SpinnakerException as e:
            print(f"[ERROR] 초기화 실패: {e}")
            return False

    def release(self):
        """카메라 및 시스템 리소스를 해제합니다."""
        try:
            if self.camera is not None:
                self.camera.DeInit()
                del self.camera
                self.camera = None
            if self.cam_list is not None:
                self.cam_list.Clear()
            if self.system is not None:
                self.system.ReleaseInstance()
                self.system = None
            self.is_initialized = False
            _log("카메라 리소스 해제 완료")
        except PySpin.SpinnakerException as e:
            print(f"[ERROR] 리소스 해제 중 오류: {e}")

    # ------------------------------------------------------------------
    # 장치 정보
    # ------------------------------------------------------------------
    def _print_device_info(self):
        """카메라 장치 정보를 출력합니다."""
        try:
            nodemap_tl = self.camera.GetTLDeviceNodeMap()
            node_info = PySpin.CCategoryPtr(nodemap_tl.GetNode("DeviceInformation"))
            if not PySpin.IsReadable(node_info):
                return
            features = node_info.GetFeatures()
            print("\n=== 카메라 정보 ===")
            for feat in features:
                nf = PySpin.CValuePtr(feat)
                if PySpin.IsReadable(nf):
                    print(f"  {nf.GetName()}: {nf.ToString()}")
            print("=" * 40)
        except PySpin.SpinnakerException as e:
            _log(f"장치 정보 읽기 실패: {e}")

    # ------------------------------------------------------------------
    # IRFormat 설정  (요구사항 1, 3)
    # ------------------------------------------------------------------
    def configure_ir_format(self) -> bool:
        """
        IRFormat 노드를 TemperatureLinear 계열로 강제 설정합니다.

        우선순위: TemperatureLinear10mK → 100mK → TemperatureLinear
        설정에 실패하면 진단 정보를 출력하고 False를 반환합니다.
        """
        _log("--- IRFormat 설정 시작 ---")

        node_ir_format = PySpin.CEnumerationPtr(self.nodemap.GetNode("IRFormat"))
        if not PySpin.IsReadable(node_ir_format) or not PySpin.IsWritable(node_ir_format):
            print("[ERROR] IRFormat 노드를 읽거나 쓸 수 없습니다.")
            self._print_ir_format_diagnostics()
            return False

        # 현재 값 로그
        current_entry = node_ir_format.GetCurrentEntry()
        current_symbolic = current_entry.GetSymbolic() if PySpin.IsReadable(current_entry) else "N/A"
        _log(f"현재 IRFormat: {current_symbolic}")

        # 우선순위 순서대로 시도
        for candidate in _IR_FORMAT_CANDIDATES:
            entry = PySpin.CEnumEntryPtr(node_ir_format.GetEntryByName(candidate))
            if PySpin.IsReadable(entry):
                node_ir_format.SetIntValue(entry.GetValue())
                self.ir_format_symbolic = candidate
                self.scale_k_per_count = _SCALE_MAP[candidate]
                _log(f"IRFormat 설정 완료: {candidate}")
                _log(f"스케일: {self.scale_k_per_count} K/count "
                     f"({int(self.scale_k_per_count * 1000)} mK)")
                return True
            else:
                _log(f"  {candidate}: 사용 불가 (not readable)")

        # 모든 후보 실패
        print("[ERROR] TemperatureLinear 계열 IRFormat을 설정할 수 없습니다.")
        self._print_ir_format_diagnostics()
        return False

    def _print_ir_format_diagnostics(self):
        """IRFormat 설정 실패 시 진단 정보를 출력합니다 (요구사항 3)."""
        print("\n" + "=" * 50)
        print("  IRFormat 진단 정보")
        print("=" * 50)

        # 현재 IRFormat
        try:
            node_ir = PySpin.CEnumerationPtr(self.nodemap.GetNode("IRFormat"))
            if PySpin.IsReadable(node_ir):
                cur = node_ir.GetCurrentEntry()
                if PySpin.IsReadable(cur):
                    print(f"  현재 IRFormat (symbolic): {cur.GetSymbolic()}")
                else:
                    print("  현재 IRFormat: 읽기 불가")
            else:
                print("  IRFormat 노드: 읽기 불가")
        except PySpin.SpinnakerException:
            print("  IRFormat 노드: 접근 실패")

        # 현재 PixelFormat
        try:
            node_pf = PySpin.CEnumerationPtr(self.nodemap.GetNode("PixelFormat"))
            if PySpin.IsReadable(node_pf):
                cur = node_pf.GetCurrentEntry()
                if PySpin.IsReadable(cur):
                    print(f"  현재 PixelFormat (symbolic): {cur.GetSymbolic()}")
        except PySpin.SpinnakerException:
            print("  PixelFormat 노드: 접근 실패")

        # 가능한 IRFormat 후보 목록
        try:
            node_ir = PySpin.CEnumerationPtr(self.nodemap.GetNode("IRFormat"))
            if PySpin.IsReadable(node_ir):
                entries = node_ir.GetEntries()
                print("  가능한 IRFormat 항목:")
                for e in entries:
                    entry = PySpin.CEnumEntryPtr(e)
                    if PySpin.IsReadable(entry):
                        print(f"    - {entry.GetSymbolic()}")
        except PySpin.SpinnakerException:
            pass

        print("=" * 50 + "\n")

    # ------------------------------------------------------------------
    # PixelFormat 설정
    # ------------------------------------------------------------------
    def configure_pixel_format(self) -> bool:
        """PixelFormat을 Mono16(우선)으로 설정합니다."""
        _log("--- PixelFormat 설정 시작 ---")

        node_pf = PySpin.CEnumerationPtr(self.nodemap.GetNode("PixelFormat"))
        if not PySpin.IsReadable(node_pf) or not PySpin.IsWritable(node_pf):
            print("[ERROR] PixelFormat 노드를 읽거나 쓸 수 없습니다.")
            return False

        # 현재 값 로그
        current_entry = node_pf.GetCurrentEntry()
        if PySpin.IsReadable(current_entry):
            _log(f"현재 PixelFormat: {current_entry.GetSymbolic()}")

        for candidate in _PIXEL_FORMAT_CANDIDATES:
            entry = PySpin.CEnumEntryPtr(node_pf.GetEntryByName(candidate))
            if PySpin.IsReadable(entry):
                node_pf.SetIntValue(entry.GetValue())
                _log(f"PixelFormat 설정 완료: {candidate}")
                return True
            else:
                _log(f"  {candidate}: 사용 불가")

        print("[WARNING] Mono16/14를 설정할 수 없습니다. 현재 값을 유지합니다.")
        return True  # 계속 진행은 허용

    # ------------------------------------------------------------------
    # AcquisitionMode 설정
    # ------------------------------------------------------------------
    def configure_acquisition_mode(self) -> bool:
        """AcquisitionMode를 SingleFrame으로 설정합니다."""
        _log("--- AcquisitionMode 설정 시작 ---")

        node_am = PySpin.CEnumerationPtr(self.nodemap.GetNode("AcquisitionMode"))
        if not PySpin.IsReadable(node_am) or not PySpin.IsWritable(node_am):
            print("[ERROR] AcquisitionMode 노드를 설정할 수 없습니다.")
            return False

        entry_single = PySpin.CEnumEntryPtr(node_am.GetEntryByName("SingleFrame"))
        if not PySpin.IsReadable(entry_single):
            print("[ERROR] SingleFrame 항목을 사용할 수 없습니다.")
            return False

        node_am.SetIntValue(entry_single.GetValue())
        _log("AcquisitionMode: SingleFrame")
        return True

    def configure_continuous_mode(self) -> bool:
        """AcquisitionMode를 Continuous로 설정합니다 (스트리밍용)."""
        _log("--- AcquisitionMode → Continuous 설정 ---")

        node_am = PySpin.CEnumerationPtr(self.nodemap.GetNode("AcquisitionMode"))
        if not PySpin.IsReadable(node_am) or not PySpin.IsWritable(node_am):
            print("[ERROR] AcquisitionMode 노드를 설정할 수 없습니다.")
            return False

        entry = PySpin.CEnumEntryPtr(node_am.GetEntryByName("Continuous"))
        if not PySpin.IsReadable(entry):
            print("[ERROR] Continuous 모드를 사용할 수 없습니다.")
            return False

        node_am.SetIntValue(entry.GetValue())
        _log("AcquisitionMode: Continuous")
        return True

    # ------------------------------------------------------------------
    # 스트리밍 (연속 취득)
    # ------------------------------------------------------------------
    def start_streaming(self) -> bool:
        """연속 취득을 시작합니다 (실시간 스트리밍용)."""
        if self._streaming:
            return True
        try:
            self.camera.BeginAcquisition()
            self._streaming = True
            _log("연속 취득 시작 (스트리밍)")
            return True
        except PySpin.SpinnakerException as e:
            print(f"[ERROR] 연속 취득 시작 실패: {e}")
            return False

    def stop_streaming(self):
        """연속 취득을 종료합니다."""
        if not self._streaming:
            return
        try:
            self.camera.EndAcquisition()
            _log("연속 취득 종료 (스트리밍)")
        except PySpin.SpinnakerException as e:
            print(f"[ERROR] 연속 취득 종료 중 오류: {e}")
        finally:
            self._streaming = False

    def get_frame(self, timeout_ms: int = 1000) -> tuple:
        """
        스트리밍 모드에서 단일 프레임을 취득합니다.

        Returns:
            (raw_data, temp_data) or (None, None) on failure
        """
        if not self._streaming or self.ir_format_symbolic is None:
            return None, None
        try:
            image_result = self.camera.GetNextImage(timeout_ms)
            if image_result.IsIncomplete():
                image_result.Release()
                return None, None
            raw_data = image_result.GetNDArray().copy()
            image_result.Release()
            temp_data = self.convert_to_temperature(raw_data)
            return raw_data, temp_data
        except PySpin.SpinnakerException:
            return None, None

    # ------------------------------------------------------------------
    # GigE 패킷 설정 (missing packet 방지)
    # ------------------------------------------------------------------
    def configure_gige(self, packet_size: int = 1400, packet_delay: int = 4000) -> None:
        """
        GigE Vision 패킷 크기 및 패킷 딜레이를 설정합니다.
        점보 패킷 미설정 환경에서는 packet_size=1400, packet_delay를 높게 설정하세요.

        Args:
            packet_size:  GevSCPSPacketSize  (기본 1400, 점보패킷 환경에서는 9000)
            packet_delay: GevSCPD inter-packet delay in ticks (기본 4000)
        """
        # GevSCPSPacketSize
        try:
            node_ps = PySpin.CIntegerPtr(self.nodemap.GetNode("GevSCPSPacketSize"))
            if PySpin.IsWritable(node_ps):
                node_ps.SetValue(packet_size)
                _log(f"GevSCPSPacketSize: {packet_size}")
            else:
                _log("GevSCPSPacketSize: 쓰기 불가 (무시)")
        except PySpin.SpinnakerException as e:
            _log(f"GevSCPSPacketSize 설정 실패 (무시): {e}")

        # GevSCPD (inter-packet delay)
        try:
            node_pd = PySpin.CIntegerPtr(self.nodemap.GetNode("GevSCPD"))
            if PySpin.IsWritable(node_pd):
                node_pd.SetValue(packet_delay)
                _log(f"GevSCPD (inter-packet delay): {packet_delay}")
            else:
                _log("GevSCPD: 쓰기 불가 (무시)")
        except PySpin.SpinnakerException as e:
            _log(f"GevSCPD 설정 실패 (무시): {e}")

    # ------------------------------------------------------------------
    # 통합 configure (IRFormat → PixelFormat → AcquisitionMode → GigE)
    # ------------------------------------------------------------------
    def configure(self) -> bool:
        """
        카메라 설정을 한 번에 수행합니다.
        IRFormat 설정 실패 시 False를 반환하여 촬영을 차단합니다.
        """
        if not self.configure_ir_format():
            return False
        self.configure_pixel_format()
        self.configure_acquisition_mode()
        self.configure_gige()

        # 설정 확인 로그
        self._print_current_settings()
        return True

    def _print_current_settings(self):
        """현재 카메라 설정 요약을 출력합니다."""
        print("\n" + "=" * 50)
        print("  현재 카메라 설정 요약")
        print("=" * 50)
        print(f"  IRFormat        : {self.ir_format_symbolic}")
        print(f"  스케일          : {self.scale_k_per_count} K/count "
              f"({int(self.scale_k_per_count * 1000)} mK)")
        print(f"  변환 공식       : T(°C) = raw × {self.scale_k_per_count} - {_KELVIN_OFFSET}")

        try:
            node_pf = PySpin.CEnumerationPtr(self.nodemap.GetNode("PixelFormat"))
            if PySpin.IsReadable(node_pf):
                cur = node_pf.GetCurrentEntry()
                if PySpin.IsReadable(cur):
                    print(f"  PixelFormat     : {cur.GetSymbolic()}")

            node_am = PySpin.CEnumerationPtr(self.nodemap.GetNode("AcquisitionMode"))
            if PySpin.IsReadable(node_am):
                cur = node_am.GetCurrentEntry()
                if PySpin.IsReadable(cur):
                    print(f"  AcquisitionMode : {cur.GetSymbolic()}")
        except PySpin.SpinnakerException:
            pass

        print("=" * 50 + "\n")

    # ------------------------------------------------------------------
    # 온도 변환 (요구사항 2) — 16-bit raw 전용
    # ------------------------------------------------------------------
    def convert_to_temperature(self, raw_data: np.ndarray) -> np.ndarray:
        """
        16-bit raw 프레임을 온도(°C)로 변환합니다.

        공식 (FLIR 문서 기준):
          T(°C) = raw × scale_k_per_count - 273.15

        8-bit 정규화 데이터를 절대 사용하지 않습니다.
        """
        if self.scale_k_per_count is None:
            raise RuntimeError(
                "scale_k_per_count가 설정되지 않았습니다. "
                "configure()를 먼저 호출하세요."
            )

        raw = raw_data.astype(np.float64)
        temp_celsius = raw * self.scale_k_per_count - _KELVIN_OFFSET

        _log(f"온도 변환 완료: scale={self.scale_k_per_count}, "
             f"raw({raw_data.min()}~{raw_data.max()}) → "
             f"temp({temp_celsius.min():.2f}~{temp_celsius.max():.2f} °C)")

        return temp_celsius

    # ------------------------------------------------------------------
    # 이미지 캡처 (요구사항 3 — 비-Linear 시 실패 처리)
    # ------------------------------------------------------------------
    def capture_image(self) -> tuple:
        """
        열화상 + 실화상을 순차 캡처합니다.

        Returns:
            (raw_data, temp_data, width, height, visual_data)
            실패 시 (None, None, 0, 0, None)
            visual_data: BGR uint8 ndarray (카메라 미지원 시 None)
        """
        if not self.is_initialized:
            print("[ERROR] 카메라가 초기화되지 않았습니다.")
            return None, None, 0, 0, None

        # IRFormat이 TemperatureLinear로 설정되지 않았으면 차단
        if self.ir_format_symbolic is None:
            print("[ERROR] IRFormat이 TemperatureLinear로 설정되지 않았습니다.")
            print("        configure()를 먼저 호출하세요.")
            return None, None, 0, 0, None

        import time as _time
        max_retries = 3
        for attempt in range(1, max_retries + 1):
            try:
                # ── 열화상 캡처 (IR) ──────────────────────────────────
                self.camera.BeginAcquisition()
                _log(f"열화상 캡처 시작 (시도 {attempt}/{max_retries}, 타임아웃: 5000 ms)...")

                image_result = self.camera.GetNextImage(5000)

                if image_result.IsIncomplete():
                    status = image_result.GetImageStatus()
                    print(f"[WARN] 이미지 불완전 (시도 {attempt}/{max_retries}): "
                          f"{PySpin.Image_GetImageStatusDescription(status)}")
                    image_result.Release()
                    self.camera.EndAcquisition()
                    if attempt < max_retries:
                        _time.sleep(0.3)
                    continue

                width = image_result.GetWidth()
                height = image_result.GetHeight()
                pixel_format_name = image_result.GetPixelFormatName()
                bits_per_pixel = image_result.GetBitsPerPixel()

                raw_data = image_result.GetNDArray().copy()
                image_result.Release()
                self.camera.EndAcquisition()

                _log(f"열화상 캡처 성공: {width}x{height}, "
                     f"PixelFormat={pixel_format_name}, BPP={bits_per_pixel}")
                _log(f"Raw: dtype={raw_data.dtype}, "
                     f"min={raw_data.min()}, max={raw_data.max()}, "
                     f"median={int(np.median(raw_data))}")

                # ── IRFormat 재검증 ───────────────────────────────────
                if not self._verify_ir_format_is_linear():
                    self._print_capture_failure_diagnostics(raw_data)
                    return None, None, 0, 0, None

                # 16-bit raw → 온도 변환
                temp_data = self.convert_to_temperature(raw_data)

                # ── 실화상 캡처 (Visual) ─────────────────────────────
                visual_data = self.capture_visual_image()

                # 결과 요약
                print(f"\n=== 촬영 결과 ===")
                print(f"  해상도       : {width} x {height}")
                print(f"  IRFormat     : {self.ir_format_symbolic}")
                print(f"  PixelFormat  : {pixel_format_name} ({bits_per_pixel} bpp)")
                print(f"  온도 범위    : {temp_data.min():.2f} ~ {temp_data.max():.2f} °C")
                print(f"  평균 온도    : {temp_data.mean():.2f} °C")
                print(f"  실화상       : {'캡처 성공' if visual_data is not None else '미지원 또는 실패'}")

                return raw_data, temp_data, width, height, visual_data

            except Exception as e:
                print(f"[ERROR] 이미지 캡처 실패 (시도 {attempt}/{max_retries}): {e}")
                try:
                    self.camera.EndAcquisition()
                except Exception:
                    pass
                if attempt < max_retries:
                    _time.sleep(0.3)

        print("[ERROR] 최대 재시도 횟수 초과 - 촬영 실패")
        return None, None, 0, 0, None

    # ------------------------------------------------------------------
    # 순차 촬영 헬퍼
    # ------------------------------------------------------------------
    def _switch_video_source(self, source_name: str) -> bool:
        """VideoSourceSelector 를 지정한 소스로 전환합니다."""
        try:
            node = PySpin.CEnumerationPtr(self.nodemap.GetNode("VideoSourceSelector"))
            if not (PySpin.IsReadable(node) and PySpin.IsWritable(node)):
                return False
            entry = PySpin.CEnumEntryPtr(node.GetEntryByName(source_name))
            if not PySpin.IsReadable(entry):
                return False
            node.SetIntValue(entry.GetValue())
            return True
        except PySpin.SpinnakerException:
            return False

    def _get_current_pixel_format(self) -> str | None:
        """현재 PixelFormat symbolic 이름을 반환합니다."""
        try:
            node = PySpin.CEnumerationPtr(self.nodemap.GetNode("PixelFormat"))
            if PySpin.IsReadable(node):
                entry = node.GetCurrentEntry()
                if PySpin.IsReadable(entry):
                    return entry.GetSymbolic()
        except PySpin.SpinnakerException:
            pass
        return None

    def _set_pixel_format(self, format_name: str) -> bool:
        """PixelFormat 을 지정한 이름으로 설정합니다."""
        try:
            node = PySpin.CEnumerationPtr(self.nodemap.GetNode("PixelFormat"))
            if not (PySpin.IsReadable(node) and PySpin.IsWritable(node)):
                return False
            entry = PySpin.CEnumEntryPtr(node.GetEntryByName(format_name))
            if not PySpin.IsReadable(entry):
                return False
            node.SetIntValue(entry.GetValue())
            _log(f"PixelFormat → {format_name}")
            return True
        except PySpin.SpinnakerException:
            return False

    @staticmethod
    def _decode_to_bgr(raw: np.ndarray, pf: str) -> np.ndarray:
        """raw NDArray 를 PixelFormat 에 따라 BGR uint8 로 변환합니다."""
        pf_lower = pf.lower()
        if "bayer" in pf_lower:
            bayer_code = {
                "bayerbg": cv2.COLOR_BAYER_BG2BGR,
                "bayergb": cv2.COLOR_BAYER_GB2BGR,
                "bayerrg": cv2.COLOR_BAYER_RG2BGR,
                "bayergr": cv2.COLOR_BAYER_GR2BGR,
            }.get(pf_lower[:7], cv2.COLOR_BAYER_RG2BGR)
            return cv2.cvtColor(raw, bayer_code)
        elif "rgb8" in pf_lower:
            return cv2.cvtColor(raw, cv2.COLOR_RGB2BGR)
        elif "bgr8" in pf_lower:
            return raw.copy()
        elif "uyvy" in pf_lower or "yuv422_8_uyvy" in pf_lower:
            # UYVY packed: PySpin은 (h, w*2) shape 으로 반환
            h = raw.shape[0]
            flat = raw.reshape(h, -1)   # (h, w*2) 보장
            return cv2.cvtColor(flat, cv2.COLOR_YUV2BGR_UYVY)
        elif "yuyv" in pf_lower or "yuv422_8" in pf_lower:
            h = raw.shape[0]
            flat = raw.reshape(h, -1)
            return cv2.cvtColor(flat, cv2.COLOR_YUV2BGR_YUYV)
        elif "ycbcr411" in pf_lower:
            # YCbCr411 planar: (h * 3/2, w) 혹은 1D — COLOR_YUV2BGR_I420 근사
            h, w = raw.shape[0], raw.shape[1] if raw.ndim > 1 else raw.shape[0]
            try:
                return cv2.cvtColor(raw.reshape(h * 3 // 2, -1), cv2.COLOR_YUV2BGR_I420)
            except Exception:
                pass
        # Mono8/Mono16 등 그레이스케일
        if raw.ndim == 2:
            gray = raw if raw.dtype == np.uint8 else cv2.normalize(
                raw, None, 0, 255, cv2.NORM_MINMAX, cv2.CV_8U)
            return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
        return raw.copy()

    def capture_visual_image(self) -> np.ndarray | None:
        """
        순차 촬영 2단계: Visual 소스로 전환해 가시광 이미지를 캡처합니다.

        순서:
          1) 현재 PixelFormat(Mono16) 저장
          2) VideoSourceSelector → Visual
          3) Visual용 PixelFormat 설정 (RGB8 → BayerRG8 → Mono8 순 시도)
          4) BeginAcquisition → GetNextImage → EndAcquisition
          5) BGR 변환
          6) PixelFormat 복원 (Mono16)
          7) VideoSourceSelector → IR 복원

        Returns:
            BGR uint8 ndarray, 또는 None (미지원 / 실패)
        """
        # ── 1. 현재 설정 저장 ─────────────────────────────────
        saved_pf = self._get_current_pixel_format()
        _log(f"[순차 촬영] 실화상 캡처 시작 (저장된 PixelFormat: {saved_pf})")

        # ── 2. VideoSource → Visual ───────────────────────────
        if not self._switch_video_source("Visual"):
            _log("VideoSourceSelector → Visual 전환 실패")
            return None

        # ── 3. Visual용 PixelFormat 설정 ──────────────────────
        # Mono8이 Visual 소스에서 확실히 동작함 (YUV422_8_UYVY는 노드 쓰기는 되지만 취득 불가)
        visual_pf_candidates = ["Mono8", "RGB8", "BGR8", "BayerRG8", "BayerBG8",
                                 "BayerGB8", "BayerGR8", "Mono16",
                                 "YUV422_8_UYVY", "YCbCr411_8_Planar"]
        set_pf = None
        for candidate in visual_pf_candidates:
            if self._set_pixel_format(candidate):
                set_pf = candidate
                break

        if set_pf is None:
            _log("Visual용 PixelFormat 설정 실패 — 현재 포맷 그대로 시도")

        # ── 4. AcquisitionMode → SingleFrame 재설정 (VideoSource 전환 후 필요할 수 있음)
        self.configure_acquisition_mode()

        # ── 5. 캡처 ───────────────────────────────────────────
        visual_data = None
        try:
            self.camera.BeginAcquisition()
            img = self.camera.GetNextImage(5000)

            if img.IsIncomplete():
                _log(f"[순차 촬영] 실화상 불완전: "
                     f"{PySpin.Image_GetImageStatusDescription(img.GetImageStatus())}")
                img.Release()
                self.camera.EndAcquisition()
            else:
                actual_pf = img.GetPixelFormatName()
                w, h      = img.GetWidth(), img.GetHeight()
                raw       = img.GetNDArray().copy()
                img.Release()
                self.camera.EndAcquisition()

                _log(f"[순차 촬영] 실화상 캡처 성공: {w}x{h}, PixelFormat={actual_pf}")

                # ── 6. BGR 변환 ───────────────────────────────
                visual_data = self._decode_to_bgr(raw, actual_pf)

        except Exception as e:
            _log(f"[순차 촬영] 실화상 캡처 실패: {e}")
            try:
                self.camera.EndAcquisition()
            except Exception:
                pass

        finally:
            # ── 7. PixelFormat 복원 ───────────────────────────
            if saved_pf:
                self._set_pixel_format(saved_pf)

            # ── 8. VideoSource → IR 복원 ─────────────────────
            self._switch_video_source("IR")
            _log(f"[순차 촬영] IR 소스 복원 완료")

        return visual_data

    def _verify_ir_format_is_linear(self) -> bool:
        """현재 IRFormat이 TemperatureLinear 계열인지 재검증합니다."""
        try:
            node_ir = PySpin.CEnumerationPtr(self.nodemap.GetNode("IRFormat"))
            if not PySpin.IsReadable(node_ir):
                return False
            entry = node_ir.GetCurrentEntry()
            if not PySpin.IsReadable(entry):
                return False
            symbolic = entry.GetSymbolic()
            return "TemperatureLinear" in symbolic
        except PySpin.SpinnakerException:
            return False

    def _print_capture_failure_diagnostics(self, raw_data: np.ndarray):
        """
        IRFormat이 TemperatureLinear가 아닐 때 진단 정보를 출력합니다.
        온도 계산은 절대 수행하지 않습니다 (요구사항 3).
        """
        print("\n" + "!" * 50)
        print("  [CAPTURE FAILED] IRFormat이 TemperatureLinear가 아닙니다")
        print("  엉뚱한 온도값 방지를 위해 온도 계산을 수행하지 않습니다.")
        print("!" * 50)

        # 현재 IRFormat
        try:
            node_ir = PySpin.CEnumerationPtr(self.nodemap.GetNode("IRFormat"))
            if PySpin.IsReadable(node_ir):
                cur = node_ir.GetCurrentEntry()
                if PySpin.IsReadable(cur):
                    print(f"  현재 IRFormat (symbolic) : {cur.GetSymbolic()}")
        except PySpin.SpinnakerException:
            print("  현재 IRFormat : 접근 실패")

        # 현재 PixelFormat
        try:
            node_pf = PySpin.CEnumerationPtr(self.nodemap.GetNode("PixelFormat"))
            if PySpin.IsReadable(node_pf):
                cur = node_pf.GetCurrentEntry()
                if PySpin.IsReadable(cur):
                    print(f"  현재 PixelFormat (symbolic) : {cur.GetSymbolic()}")
        except PySpin.SpinnakerException:
            print("  현재 PixelFormat : 접근 실패")

        # Raw 통계
        print(f"  Raw min    : {raw_data.min()}")
        print(f"  Raw max    : {raw_data.max()}")
        print(f"  Raw median : {int(np.median(raw_data))}")

        # 가능한 IRFormat 후보
        try:
            node_ir = PySpin.CEnumerationPtr(self.nodemap.GetNode("IRFormat"))
            if PySpin.IsReadable(node_ir):
                entries = node_ir.GetEntries()
                print("  사용 가능한 IRFormat 항목:")
                for e in entries:
                    entry = PySpin.CEnumEntryPtr(e)
                    if PySpin.IsReadable(entry):
                        marker = " ← TemperatureLinear" if "TemperatureLinear" in entry.GetSymbolic() else ""
                        print(f"    - {entry.GetSymbolic()}{marker}")
        except PySpin.SpinnakerException:
            pass

        print("!" * 50 + "\n")

    # ------------------------------------------------------------------
    # 픽셀 값 조회
    # ------------------------------------------------------------------
    def get_pixel_value(self, raw_data: np.ndarray,
                        temp_data: np.ndarray,
                        x: int, y: int) -> dict:
        """특정 픽셀의 raw 값과 온도를 반환합니다."""
        if raw_data is None or temp_data is None:
            return None

        h, w = raw_data.shape[:2]
        if not (0 <= x < w and 0 <= y < h):
            print(f"[ERROR] 좌표 ({x},{y})가 범위를 벗어남 (0~{w-1}, 0~{h-1})")
            return None

        return {
            "x": x,
            "y": y,
            "raw_value": int(raw_data[y, x]),
            "temperature_celsius": round(float(temp_data[y, x]), 2),
        }

    def get_all_pixel_stats(self, raw_data: np.ndarray,
                            temp_data: np.ndarray) -> dict:
        """전체 이미지의 raw/온도 통계를 반환합니다."""
        if raw_data is None or temp_data is None:
            return None
        return {
            "shape": list(raw_data.shape),
            "dtype": str(raw_data.dtype),
            "ir_format": self.ir_format_symbolic,
            "scale_k_per_count": self.scale_k_per_count,
            "raw_min": int(raw_data.min()),
            "raw_max": int(raw_data.max()),
            "raw_mean": round(float(raw_data.mean()), 2),
            "raw_median": int(np.median(raw_data)),
            "temp_min_celsius": round(float(temp_data.min()), 2),
            "temp_max_celsius": round(float(temp_data.max()), 2),
            "temp_mean_celsius": round(float(temp_data.mean()), 2),
            "temp_median_celsius": round(float(np.median(temp_data)), 2),
        }

    # ------------------------------------------------------------------
    # 저장
    # ------------------------------------------------------------------
    def save_image(self, raw_data: np.ndarray,
                   temp_data: np.ndarray,
                   save_dir: str = "./captured",
                   visual_data: np.ndarray | None = None) -> dict:
        """이미지와 온도 데이터를 저장합니다."""
        if raw_data is None or temp_data is None:
            print("[ERROR] 저장할 데이터가 없습니다.")
            return None

        save_path = Path(save_dir)
        save_path.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        saved = {}

        # 1) 16-bit raw TIFF
        f = save_path / f"thermal_{ts}_raw.tiff"
        ok, buf = cv2.imencode(".tiff", raw_data)
        if ok:
            f.write_bytes(buf.tobytes())
        saved["raw_tiff"] = str(f)
        _log(f"저장: {f}")

        # 2) NumPy (raw)
        f = save_path / f"thermal_{ts}_raw.npy"
        np.save(str(f), raw_data)
        saved["raw_npy"] = str(f)
        _log(f"저장: {f}")

        # 3) 온도 CSV (16-bit raw → 온도 변환 결과)
        f = save_path / f"thermal_{ts}_temperature.csv"
        np.savetxt(str(f), temp_data, delimiter=",", fmt="%.2f")
        saved["temperature_csv"] = str(f)
        _log(f"저장: {f}")

        # 4) 컬러맵 시각화 (디스플레이 전용 — 온도 계산에 사용하지 않음)
        f = save_path / f"thermal_{ts}_colormap.png"
        normalized = cv2.normalize(raw_data, None, 0, 255,
                                   cv2.NORM_MINMAX, cv2.CV_8U)
        colormap = cv2.applyColorMap(normalized, cv2.COLORMAP_JET)
        t_min, t_max = temp_data.min(), temp_data.max()
        cv2.putText(colormap, f"Min: {t_min:.1f}C", (10, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        cv2.putText(colormap, f"Max: {t_max:.1f}C", (10, 60),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        cv2.putText(colormap, f"Avg: {temp_data.mean():.1f}C", (10, 90),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        ok, buf = cv2.imencode(".png", colormap)
        if ok:
            f.write_bytes(buf.tobytes())
        saved["colormap"] = str(f)
        _log(f"저장: {f}")

        # 5) 실화상 PNG
        if visual_data is not None:
            f = save_path / f"thermal_{ts}_visual.png"
            ok, buf = cv2.imencode(".png", visual_data)
            if ok:
                f.write_bytes(buf.tobytes())
            saved["visual_png"] = str(f)
            _log(f"저장: {f}")

        # 6) 메타데이터 JSON
        f = save_path / f"thermal_{ts}_metadata.json"
        meta = self.get_all_pixel_stats(raw_data, temp_data)
        meta["timestamp"] = ts
        meta["conversion_formula"] = (
            f"T(C) = raw * {self.scale_k_per_count} - {_KELVIN_OFFSET}"
        )
        meta["files"] = saved
        with open(f, "w", encoding="utf-8") as fp:
            json.dump(meta, fp, indent=2, ensure_ascii=False)
        saved["metadata"] = str(f)
        _log(f"저장: {f}")

        print(f"\n=== 파일 저장 완료 ({save_path}) ===")
        for key, path in saved.items():
            print(f"  {key:20s}: {path}")

        return saved


# ═══════════════════════════════════════════════════════════════════════════
# 메인
# ═══════════════════════════════════════════════════════════════════════════
def main():
    print("=" * 50)
    print("  FLIR A70 열화상 온도 측정 (Spinnaker SDK)")
    print("=" * 50)

    capture = SpinnakerThermalCapture()

    try:
        # 1. 초기화
        if not capture.initialize():
            return 1

        # 2. 카메라 설정 (IRFormat → PixelFormat → AcquisitionMode)
        #    IRFormat이 TemperatureLinear가 아니면 여기서 중단
        if not capture.configure():
            print("\n[ABORT] IRFormat을 TemperatureLinear로 설정할 수 없습니다.")
            print("        FLIR 웹 UI에서 IRFormat 설정을 확인하세요.")
            return 1

        # 3. 캡처
        raw_data, temp_data, width, height, visual_data = capture.capture_image()

        if raw_data is None:
            print("\n[ABORT] 촬영 실패")
            return 1

        # 4. 통계
        stats = capture.get_all_pixel_stats(raw_data, temp_data)
        print("\n=== 픽셀 데이터 통계 ===")
        for k, v in stats.items():
            print(f"  {k}: {v}")

        # 5. 중앙 픽셀
        cx, cy = width // 2, height // 2
        pixel = capture.get_pixel_value(raw_data, temp_data, cx, cy)
        print(f"\n=== 중앙 픽셀 ({cx}, {cy}) ===")
        for k, v in pixel.items():
            print(f"  {k}: {v}")

        # 6. 저장
        capture.save_image(raw_data, temp_data, visual_data=visual_data)

        print("\n촬영 완료!")
        return 0

    except Exception as e:
        print(f"[ERROR] 예외 발생: {e}")
        return 1

    finally:
        capture.release()


if __name__ == "__main__":
    sys.exit(main())
