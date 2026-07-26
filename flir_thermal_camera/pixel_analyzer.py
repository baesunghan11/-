"""
열화상 이미지 픽셀 데이터 분석 유틸리티
저장된 열화상 데이터에서 픽셀 값과 온도를 분석합니다.
"""

import numpy as np
import cv2
import matplotlib.pyplot as plt
from pathlib import Path


class ThermalPixelAnalyzer:
    """열화상 픽셀 데이터 분석기"""

    def __init__(self, data_path: str = None):
        """
        Args:
            data_path: .npy 또는 .tiff 파일 경로
        """
        self.raw_data = None
        self.temperature_data = None

        if data_path:
            self.load_data(data_path)

    def load_data(self, file_path: str) -> bool:
        """데이터 파일을 로드합니다."""
        path = Path(file_path)

        if not path.exists():
            print(f"파일을 찾을 수 없습니다: {file_path}")
            return False

        try:
            if path.suffix == '.npy':
                self.raw_data = np.load(str(path))
            elif path.suffix in ['.tiff', '.tif']:
                self.raw_data = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
            else:
                print(f"지원하지 않는 형식: {path.suffix}")
                return False

            # 온도 변환
            self.temperature_data = self._convert_to_temperature(self.raw_data)

            print(f"데이터 로드 완료: {self.raw_data.shape}")
            return True

        except Exception as e:
            print(f"데이터 로드 실패: {e}")
            return False

    def _convert_to_temperature(self, raw_data: np.ndarray) -> np.ndarray:
        """원시 데이터를 온도(°C)로 변환합니다."""
        # Linear 모드: 0.01K 해상도
        return (raw_data.astype(np.float64) / 100.0) - 273.15

    def get_pixel(self, x: int, y: int) -> dict:
        """특정 좌표의 픽셀 데이터를 반환합니다."""
        if self.raw_data is None:
            return None

        h, w = self.raw_data.shape[:2]
        if not (0 <= x < w and 0 <= y < h):
            return None

        return {
            'position': (x, y),
            'raw_value': int(self.raw_data[y, x]),
            'temperature_celsius': round(float(self.temperature_data[y, x]), 2)
        }

    def get_region(self, x1: int, y1: int, x2: int, y2: int) -> dict:
        """특정 영역의 픽셀 데이터 통계를 반환합니다."""
        if self.raw_data is None:
            return None

        region_raw = self.raw_data[y1:y2, x1:x2]
        region_temp = self.temperature_data[y1:y2, x1:x2]

        return {
            'region': ((x1, y1), (x2, y2)),
            'size': region_raw.shape,
            'raw_min': int(region_raw.min()),
            'raw_max': int(region_raw.max()),
            'raw_mean': round(float(region_raw.mean()), 2),
            'temp_min': round(float(region_temp.min()), 2),
            'temp_max': round(float(region_temp.max()), 2),
            'temp_mean': round(float(region_temp.mean()), 2),
            'temp_std': round(float(region_temp.std()), 2)
        }

    def get_row_data(self, row: int) -> np.ndarray:
        """특정 행의 온도 데이터를 반환합니다."""
        if self.temperature_data is None:
            return None
        return self.temperature_data[row, :]

    def get_column_data(self, col: int) -> np.ndarray:
        """특정 열의 온도 데이터를 반환합니다."""
        if self.temperature_data is None:
            return None
        return self.temperature_data[:, col]

    def find_hotspot(self) -> dict:
        """가장 높은 온도 지점을 찾습니다."""
        if self.temperature_data is None:
            return None

        max_idx = np.unravel_index(
            np.argmax(self.temperature_data),
            self.temperature_data.shape
        )
        return {
            'position': (int(max_idx[1]), int(max_idx[0])),  # (x, y)
            'temperature': round(float(self.temperature_data[max_idx]), 2)
        }

    def find_coldspot(self) -> dict:
        """가장 낮은 온도 지점을 찾습니다."""
        if self.temperature_data is None:
            return None

        min_idx = np.unravel_index(
            np.argmin(self.temperature_data),
            self.temperature_data.shape
        )
        return {
            'position': (int(min_idx[1]), int(min_idx[0])),  # (x, y)
            'temperature': round(float(self.temperature_data[min_idx]), 2)
        }

    def get_temperature_histogram(self, bins: int = 50) -> tuple:
        """온도 히스토그램 데이터를 반환합니다."""
        if self.temperature_data is None:
            return None, None

        hist, bin_edges = np.histogram(self.temperature_data.flatten(), bins=bins)
        return hist, bin_edges

    def visualize(self, save_path: str = None):
        """열화상 이미지와 분석 결과를 시각화합니다."""
        if self.temperature_data is None:
            print("데이터가 없습니다.")
            return

        fig, axes = plt.subplots(2, 2, figsize=(12, 10))

        # 1. 열화상 이미지 (컬러맵)
        im1 = axes[0, 0].imshow(self.temperature_data, cmap='jet')
        axes[0, 0].set_title('Temperature Map (°C)')
        plt.colorbar(im1, ax=axes[0, 0])

        # Hotspot/Coldspot 표시
        hotspot = self.find_hotspot()
        coldspot = self.find_coldspot()
        axes[0, 0].plot(hotspot['position'][0], hotspot['position'][1],
                        'r^', markersize=10, label=f"Max: {hotspot['temperature']}°C")
        axes[0, 0].plot(coldspot['position'][0], coldspot['position'][1],
                        'bv', markersize=10, label=f"Min: {coldspot['temperature']}°C")
        axes[0, 0].legend()

        # 2. 히스토그램
        hist, bins = self.get_temperature_histogram()
        axes[0, 1].bar(bins[:-1], hist, width=np.diff(bins), edgecolor='black')
        axes[0, 1].set_xlabel('Temperature (°C)')
        axes[0, 1].set_ylabel('Pixel Count')
        axes[0, 1].set_title('Temperature Distribution')

        # 3. 중앙 행 프로파일
        h, w = self.temperature_data.shape
        center_row = self.get_row_data(h // 2)
        axes[1, 0].plot(center_row)
        axes[1, 0].set_xlabel('X Position (pixel)')
        axes[1, 0].set_ylabel('Temperature (°C)')
        axes[1, 0].set_title(f'Horizontal Profile (Row {h // 2})')
        axes[1, 0].grid(True)

        # 4. 중앙 열 프로파일
        center_col = self.get_column_data(w // 2)
        axes[1, 1].plot(center_col)
        axes[1, 1].set_xlabel('Y Position (pixel)')
        axes[1, 1].set_ylabel('Temperature (°C)')
        axes[1, 1].set_title(f'Vertical Profile (Column {w // 2})')
        axes[1, 1].grid(True)

        plt.tight_layout()

        if save_path:
            plt.savefig(save_path, dpi=150)
            print(f"시각화 저장: {save_path}")

        plt.show()

    def export_to_csv(self, output_path: str, data_type: str = 'temperature'):
        """데이터를 CSV로 내보냅니다."""
        if data_type == 'temperature':
            data = self.temperature_data
            fmt = '%.2f'
        else:
            data = self.raw_data
            fmt = '%d'

        np.savetxt(output_path, data, delimiter=',', fmt=fmt)
        print(f"CSV 내보내기 완료: {output_path}")


def main():
    """픽셀 분석 데모"""
    import sys

    if len(sys.argv) < 2:
        print("사용법: python pixel_analyzer.py <데이터파일.npy>")
        print("\n예시:")
        print("  python pixel_analyzer.py captured/thermal_20240101_120000_data.npy")
        return

    file_path = sys.argv[1]

    analyzer = ThermalPixelAnalyzer(file_path)

    if analyzer.raw_data is None:
        return

    # 전체 통계
    h, w = analyzer.raw_data.shape
    print("\n=== 전체 이미지 정보 ===")
    print(f"  해상도: {w} x {h}")

    # 중앙 픽셀
    center = analyzer.get_pixel(w // 2, h // 2)
    print(f"\n=== 중앙 픽셀 ===")
    print(f"  위치: {center['position']}")
    print(f"  Raw 값: {center['raw_value']}")
    print(f"  온도: {center['temperature_celsius']}°C")

    # Hotspot / Coldspot
    hotspot = analyzer.find_hotspot()
    coldspot = analyzer.find_coldspot()
    print(f"\n=== 온도 극값 ===")
    print(f"  최고온도: {hotspot['temperature']}°C at {hotspot['position']}")
    print(f"  최저온도: {coldspot['temperature']}°C at {coldspot['position']}")

    # 중앙 영역 통계
    margin = min(w, h) // 4
    cx, cy = w // 2, h // 2
    region = analyzer.get_region(cx - margin, cy - margin, cx + margin, cy + margin)
    print(f"\n=== 중앙 영역 통계 ===")
    print(f"  영역: {region['region']}")
    print(f"  평균 온도: {region['temp_mean']}°C")
    print(f"  온도 범위: {region['temp_min']}°C ~ {region['temp_max']}°C")
    print(f"  표준편차: {region['temp_std']}°C")

    # 시각화
    analyzer.visualize()


if __name__ == "__main__":
    main()
