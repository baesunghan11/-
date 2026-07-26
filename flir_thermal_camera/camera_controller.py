"""
FLIR A70 열화상 카메라 제어 모듈
GigE Vision 연결을 통해 카메라를 제어하고 온도 데이터가 포함된 이미지를 캡처합니다.
"""

import numpy as np
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple
import struct

try:
    import PySpin
    PYSPIN_AVAILABLE = True
except ImportError:
    PYSPIN_AVAILABLE = False
    print("PySpin을 사용할 수 없습니다. FLIR Spinnaker SDK를 설치하세요.")


class FLIRCameraController:
    """FLIR A70 열화상 카메라 컨트롤러"""

    def __init__(self):
        self.system = None
        self.camera = None
        self.cam_list = None
        self.is_connected = False
        self.is_streaming = False

        # A70 카메라 기본 radiometric 파라미터
        self.emissivity = 0.95  # 식물 방사율
        self.reflected_temp = 20.0  # 반사 온도 (°C)
        self.atmospheric_temp = 20.0  # 대기 온도 (°C)
        self.object_distance = 1.0  # 측정 거리 (m)
        self.relative_humidity = 50.0  # 상대 습도 (%)

    def connect(self) -> bool:
        """카메라에 연결합니다."""
        if not PYSPIN_AVAILABLE:
            print("PySpin SDK가 설치되지 않았습니다.")
            return False

        try:
            self.system = PySpin.System.GetInstance()
            self.cam_list = self.system.GetCameras()

            if self.cam_list.GetSize() == 0:
                print("연결된 카메라가 없습니다.")
                self.cam_list.Clear()
                self.system.ReleaseInstance()
                return False

            # 첫 번째 카메라 선택
            self.camera = self.cam_list.GetByIndex(0)
            self.camera.Init()

            # 카메라 정보 출력
            nodemap = self.camera.GetTLDeviceNodeMap()
            device_info = self._get_device_info(nodemap)
            print(f"카메라 연결됨: {device_info}")

            self.is_connected = True
            return True

        except PySpin.SpinnakerException as e:
            print(f"카메라 연결 실패: {e}")
            return False

    def _get_device_info(self, nodemap) -> str:
        """카메라 장치 정보를 가져옵니다."""
        try:
            node_device_info = PySpin.CCategoryPtr(nodemap.GetNode('DeviceInformation'))
            if PySpin.IsReadable(node_device_info):
                features = node_device_info.GetFeatures()
                info_parts = []
                for feature in features:
                    node_feature = PySpin.CValuePtr(feature)
                    if PySpin.IsReadable(node_feature):
                        info_parts.append(f"{node_feature.GetName()}: {node_feature.ToString()}")
                return ", ".join(info_parts[:3])  # 처음 3개 정보만
        except:
            pass
        return "Unknown Device"

    def set_radiometric_params(self, emissivity: float = None,
                                reflected_temp: float = None,
                                object_distance: float = None,
                                relative_humidity: float = None):
        """Radiometric 파라미터를 설정합니다."""
        if emissivity is not None:
            self.emissivity = emissivity
        if reflected_temp is not None:
            self.reflected_temp = reflected_temp
        if object_distance is not None:
            self.object_distance = object_distance
        if relative_humidity is not None:
            self.relative_humidity = relative_humidity

        if self.is_connected and self.camera is not None:
            try:
                nodemap = self.camera.GetNodeMap()

                # 카메라에 직접 파라미터 설정 시도
                self._set_node_value(nodemap, "ObjectEmissivity", self.emissivity)
                self._set_node_value(nodemap, "ReflectedTemperature", self.reflected_temp + 273.15)
                self._set_node_value(nodemap, "ObjectDistance", self.object_distance)
                self._set_node_value(nodemap, "RelativeHumidity", self.relative_humidity)

            except Exception as e:
                print(f"파라미터 설정 중 오류 (무시 가능): {e}")

    def _set_node_value(self, nodemap, node_name: str, value):
        """노드 값을 설정합니다."""
        try:
            node = nodemap.GetNode(node_name)
            if PySpin.IsWritable(node):
                if isinstance(value, float):
                    PySpin.CFloatPtr(node).SetValue(value)
                elif isinstance(value, int):
                    PySpin.CIntegerPtr(node).SetValue(value)
        except:
            pass

    def start_acquisition(self) -> bool:
        """이미지 획득을 시작합니다."""
        if not self.is_connected:
            print("카메라가 연결되지 않았습니다.")
            return False

        try:
            # 획득 모드를 연속으로 설정
            nodemap = self.camera.GetNodeMap()
            node_acquisition_mode = PySpin.CEnumerationPtr(nodemap.GetNode('AcquisitionMode'))

            if PySpin.IsWritable(node_acquisition_mode):
                node_acquisition_mode_continuous = node_acquisition_mode.GetEntryByName('Continuous')
                if PySpin.IsReadable(node_acquisition_mode_continuous):
                    acquisition_mode_continuous = node_acquisition_mode_continuous.GetValue()
                    node_acquisition_mode.SetIntValue(acquisition_mode_continuous)

            self.camera.BeginAcquisition()
            self.is_streaming = True
            print("이미지 획득 시작")
            return True

        except PySpin.SpinnakerException as e:
            print(f"획득 시작 실패: {e}")
            return False

    def stop_acquisition(self):
        """이미지 획득을 중지합니다."""
        if self.is_streaming and self.camera is not None:
            try:
                self.camera.EndAcquisition()
                self.is_streaming = False
                print("이미지 획득 중지")
            except PySpin.SpinnakerException as e:
                print(f"획득 중지 실패: {e}")

    def capture_single(self) -> Tuple[Optional[np.ndarray], Optional[np.ndarray]]:
        """
        단일 이미지를 캡처합니다.

        Returns:
            Tuple[raw_image, temperature_image]:
                - raw_image: 원시 16비트 이미지 데이터
                - temperature_image: 온도로 변환된 이미지 (°C)
        """
        if not self.is_connected:
            print("카메라가 연결되지 않았습니다.")
            return None, None

        was_streaming = self.is_streaming

        try:
            if not self.is_streaming:
                self.start_acquisition()

            # 이미지 획득
            image_result = self.camera.GetNextImage(2000)  # 2초 타임아웃

            if image_result.IsIncomplete():
                print(f"이미지가 불완전합니다: {image_result.GetImageStatus()}")
                image_result.Release()
                return None, None

            # 이미지 데이터 추출
            width = image_result.GetWidth()
            height = image_result.GetHeight()

            # 16비트 원시 데이터 가져오기
            raw_data = image_result.GetNDArray()

            # 온도로 변환
            temperature_data = self._convert_to_temperature(raw_data)

            image_result.Release()

            if not was_streaming:
                self.stop_acquisition()

            return raw_data.copy(), temperature_data

        except PySpin.SpinnakerException as e:
            print(f"이미지 캡처 실패: {e}")
            return None, None

    def _convert_to_temperature(self, raw_data: np.ndarray) -> np.ndarray:
        """
        원시 데이터를 온도(°C)로 변환합니다.

        FLIR A70의 경우, 출력 형식에 따라 변환 방식이 다릅니다.
        Linear 모드: T(°C) = (raw_value / 100) - 273.15
        또는 카메라 설정에 따라 다른 스케일 사용
        """
        # A70 기본 변환 (Linear Temperature 모드 가정)
        # 실제 변환 계수는 카메라 설정에 따라 조정 필요

        # 방법 1: Linear (0.01K resolution)
        temperature = (raw_data.astype(np.float64) / 100.0) - 273.15

        # 방사율 보정 적용
        if self.emissivity != 1.0:
            # 간단한 방사율 보정
            reflected_contribution = (1 - self.emissivity) * self.reflected_temp
            temperature = (temperature - reflected_contribution) / self.emissivity

        return temperature

    def save_thermal_image(self, raw_data: np.ndarray, temperature_data: np.ndarray,
                           save_path: str = None, prefix: str = "thermal") -> dict:
        """
        열화상 이미지를 저장합니다.

        Args:
            raw_data: 원시 16비트 이미지 데이터
            temperature_data: 온도 데이터 (°C)
            save_path: 저장 경로 (기본값: 현재 디렉토리)
            prefix: 파일명 접두사

        Returns:
            저장된 파일 경로들을 담은 딕셔너리
        """
        import cv2
        from PIL import Image

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        if save_path is None:
            save_path = Path.cwd() / "captured_images"
        else:
            save_path = Path(save_path)

        save_path.mkdir(parents=True, exist_ok=True)

        saved_files = {}

        # 1. 원시 데이터 저장 (16비트 TIFF)
        raw_filename = save_path / f"{prefix}_{timestamp}_raw.tiff"
        Image.fromarray(raw_data).save(str(raw_filename))
        saved_files['raw'] = str(raw_filename)

        # 2. 온도 데이터 저장 (NumPy 형식)
        temp_filename = save_path / f"{prefix}_{timestamp}_temperature.npy"
        np.save(str(temp_filename), temperature_data)
        saved_files['temperature_npy'] = str(temp_filename)

        # 3. 온도 데이터를 CSV로도 저장
        csv_filename = save_path / f"{prefix}_{timestamp}_temperature.csv"
        np.savetxt(str(csv_filename), temperature_data, delimiter=',', fmt='%.2f')
        saved_files['temperature_csv'] = str(csv_filename)

        # 4. 시각화용 컬러맵 이미지 저장
        colormap_filename = save_path / f"{prefix}_{timestamp}_colormap.png"

        # 온도 범위 정규화
        temp_min = np.min(temperature_data)
        temp_max = np.max(temperature_data)
        normalized = ((temperature_data - temp_min) / (temp_max - temp_min) * 255).astype(np.uint8)

        # 컬러맵 적용 (COLORMAP_JET: 파란색=저온, 빨간색=고온)
        colormap_image = cv2.applyColorMap(normalized, cv2.COLORMAP_JET)

        # 온도 범위 텍스트 추가
        cv2.putText(colormap_image, f"Min: {temp_min:.1f}C", (10, 25),
                   cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
        cv2.putText(colormap_image, f"Max: {temp_max:.1f}C", (10, 50),
                   cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)

        cv2.imwrite(str(colormap_filename), colormap_image)
        saved_files['colormap'] = str(colormap_filename)

        # 5. 메타데이터 저장
        metadata = {
            'timestamp': timestamp,
            'emissivity': self.emissivity,
            'reflected_temp': self.reflected_temp,
            'object_distance': self.object_distance,
            'relative_humidity': self.relative_humidity,
            'temp_min': float(temp_min),
            'temp_max': float(temp_max),
            'temp_mean': float(np.mean(temperature_data)),
            'image_width': raw_data.shape[1],
            'image_height': raw_data.shape[0]
        }

        import json
        meta_filename = save_path / f"{prefix}_{timestamp}_metadata.json"
        with open(meta_filename, 'w', encoding='utf-8') as f:
            json.dump(metadata, f, indent=2, ensure_ascii=False)
        saved_files['metadata'] = str(meta_filename)

        print(f"\n저장 완료:")
        print(f"  - 원시 이미지: {saved_files['raw']}")
        print(f"  - 온도 데이터 (NPY): {saved_files['temperature_npy']}")
        print(f"  - 온도 데이터 (CSV): {saved_files['temperature_csv']}")
        print(f"  - 컬러맵 이미지: {saved_files['colormap']}")
        print(f"  - 메타데이터: {saved_files['metadata']}")
        print(f"\n온도 범위: {temp_min:.2f}°C ~ {temp_max:.2f}°C (평균: {metadata['temp_mean']:.2f}°C)")

        return saved_files

    def disconnect(self):
        """카메라 연결을 해제합니다."""
        if self.is_streaming:
            self.stop_acquisition()

        if self.camera is not None:
            try:
                self.camera.DeInit()
            except:
                pass
            self.camera = None

        if self.cam_list is not None:
            self.cam_list.Clear()
            self.cam_list = None

        if self.system is not None:
            self.system.ReleaseInstance()
            self.system = None

        self.is_connected = False
        print("카메라 연결 해제됨")

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.disconnect()
        return False


# 대안: Harvesters 기반 컨트롤러 (GenICam 범용)
class GenICamCameraController:
    """GenICam/Harvesters 기반 카메라 컨트롤러 (대안)"""

    def __init__(self, cti_file: str = None):
        """
        Args:
            cti_file: GenTL Producer 파일 경로 (.cti)
                     FLIR: "C:/Program Files/FLIR Systems/Spinnaker/bin64/vs2015/FLIR_GenTL.cti"
        """
        self.cti_file = cti_file
        self.harvester = None
        self.ia = None  # ImageAcquirer
        self.is_connected = False

    def connect(self) -> bool:
        """카메라에 연결합니다."""
        try:
            from harvesters.core import Harvester

            self.harvester = Harvester()

            if self.cti_file:
                self.harvester.add_file(self.cti_file)
            else:
                # 기본 FLIR GenTL 경로 시도
                default_paths = [
                    "C:/Program Files/FLIR Systems/Spinnaker/bin64/vs2015/FLIR_GenTL.cti",
                    "C:/Program Files/FLIR Systems/Spinnaker/bin/vs2015/FLIR_GenTL.cti",
                ]
                for path in default_paths:
                    if Path(path).exists():
                        self.harvester.add_file(path)
                        break

            self.harvester.update()

            if len(self.harvester.device_info_list) == 0:
                print("연결된 카메라가 없습니다.")
                return False

            # 첫 번째 카메라 연결
            self.ia = self.harvester.create_image_acquirer(0)
            self.is_connected = True

            print(f"카메라 연결됨: {self.harvester.device_info_list[0]}")
            return True

        except Exception as e:
            print(f"카메라 연결 실패: {e}")
            return False

    def capture_single(self) -> Tuple[Optional[np.ndarray], Optional[np.ndarray]]:
        """단일 이미지를 캡처합니다."""
        if not self.is_connected or self.ia is None:
            return None, None

        try:
            self.ia.start_acquisition()

            with self.ia.fetch_buffer() as buffer:
                component = buffer.payload.components[0]
                raw_data = component.data.reshape(component.height, component.width)

                # 온도 변환 (Linear mode 가정)
                temperature_data = (raw_data.astype(np.float64) / 100.0) - 273.15

            self.ia.stop_acquisition()
            return raw_data.copy(), temperature_data

        except Exception as e:
            print(f"이미지 캡처 실패: {e}")
            return None, None

    def disconnect(self):
        """연결을 해제합니다."""
        if self.ia is not None:
            self.ia.destroy()
            self.ia = None

        if self.harvester is not None:
            self.harvester.reset()
            self.harvester = None

        self.is_connected = False
