"""
FLIR A70 열화상 카메라 촬영 프로그램
작물 온도 측정을 위한 열화상 이미지 캡처 및 저장
"""

import argparse
import time
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

from camera_controller import FLIRCameraController


class ThermalCapture:
    """열화상 촬영 관리 클래스"""

    def __init__(self, save_path: str = None):
        """
        Args:
            save_path: 이미지 저장 경로
        """
        self.camera = FLIRCameraController()
        self.save_path = save_path or str(Path.cwd() / "captured_images")
        self.auto_capture_running = False
        self._stop_event = threading.Event()

    def setup_camera(self, emissivity: float = 0.95,
                     object_distance: float = 1.0) -> bool:
        """
        카메라를 설정합니다.

        Args:
            emissivity: 측정 대상의 방사율 (식물: 0.95~0.98)
            object_distance: 카메라와 대상 간 거리 (m)
        """
        if not self.camera.connect():
            return False

        # 식물 측정에 적합한 파라미터 설정
        self.camera.set_radiometric_params(
            emissivity=emissivity,
            object_distance=object_distance,
            reflected_temp=25.0,  # 주변 반사 온도
            relative_humidity=60.0  # 습도
        )

        print(f"\n카메라 설정 완료:")
        print(f"  - 방사율: {emissivity}")
        print(f"  - 측정 거리: {object_distance}m")
        print(f"  - 저장 경로: {self.save_path}")

        return True

    def capture_single_image(self, prefix: str = "crop_thermal") -> Optional[dict]:
        """
        단일 이미지를 촬영하고 저장합니다.

        Args:
            prefix: 파일명 접두사

        Returns:
            저장된 파일 정보 딕셔너리 (실패 시 None)
        """
        print("\n촬영 중...")

        raw_data, temperature_data = self.camera.capture_single()

        if raw_data is None:
            print("촬영 실패!")
            return None

        # 이미지 저장
        saved_files = self.camera.save_thermal_image(
            raw_data,
            temperature_data,
            save_path=self.save_path,
            prefix=prefix
        )

        return saved_files

    def start_auto_capture(self, interval_seconds: float = 60.0,
                           total_count: int = None,
                           prefix: str = "auto_thermal"):
        """
        자동 촬영을 시작합니다.

        Args:
            interval_seconds: 촬영 간격 (초)
            total_count: 총 촬영 횟수 (None이면 무한)
            prefix: 파일명 접두사
        """
        self._stop_event.clear()
        self.auto_capture_running = True

        print(f"\n자동 촬영 시작:")
        print(f"  - 촬영 간격: {interval_seconds}초")
        print(f"  - 촬영 횟수: {'무제한' if total_count is None else total_count}")
        print("  - 중지하려면 Ctrl+C를 누르세요.\n")

        count = 0
        try:
            while self.auto_capture_running:
                if total_count is not None and count >= total_count:
                    break

                count += 1
                timestamp = datetime.now().strftime("%H:%M:%S")
                print(f"[{timestamp}] 자동 촬영 #{count}")

                self.capture_single_image(prefix=f"{prefix}_{count:04d}")

                # 다음 촬영까지 대기
                if total_count is None or count < total_count:
                    if self._stop_event.wait(interval_seconds):
                        break

        except KeyboardInterrupt:
            print("\n사용자에 의해 자동 촬영 중지됨")

        self.auto_capture_running = False
        print(f"\n자동 촬영 완료: 총 {count}장 촬영됨")

    def stop_auto_capture(self):
        """자동 촬영을 중지합니다."""
        self._stop_event.set()
        self.auto_capture_running = False

    def close(self):
        """리소스를 정리합니다."""
        self.stop_auto_capture()
        self.camera.disconnect()


def interactive_mode(capture: ThermalCapture):
    """대화형 모드로 실행합니다."""
    print("\n" + "=" * 50)
    print("FLIR A70 열화상 카메라 - 대화형 모드")
    print("=" * 50)
    print("\n명령어:")
    print("  c, capture  - 단일 촬영")
    print("  a, auto     - 자동 촬영 시작")
    print("  s, stop     - 자동 촬영 중지")
    print("  q, quit     - 프로그램 종료")
    print("  h, help     - 도움말 표시")
    print()

    while True:
        try:
            cmd = input("명령 입력 > ").strip().lower()

            if cmd in ['c', 'capture']:
                capture.capture_single_image()

            elif cmd in ['a', 'auto']:
                try:
                    interval = float(input("촬영 간격(초) [기본값: 60]: ") or "60")
                    count_input = input("촬영 횟수 [Enter=무제한]: ")
                    count = int(count_input) if count_input else None

                    # 별도 스레드에서 자동 촬영 실행
                    auto_thread = threading.Thread(
                        target=capture.start_auto_capture,
                        kwargs={'interval_seconds': interval, 'total_count': count}
                    )
                    auto_thread.start()

                except ValueError:
                    print("잘못된 입력입니다.")

            elif cmd in ['s', 'stop']:
                capture.stop_auto_capture()
                print("자동 촬영 중지됨")

            elif cmd in ['q', 'quit', 'exit']:
                break

            elif cmd in ['h', 'help']:
                print("\n명령어:")
                print("  c, capture  - 단일 촬영")
                print("  a, auto     - 자동 촬영 시작")
                print("  s, stop     - 자동 촬영 중지")
                print("  q, quit     - 프로그램 종료")
                print()

            elif cmd:
                print(f"알 수 없는 명령: {cmd}")

        except KeyboardInterrupt:
            print("\n")
            break
        except EOFError:
            break


def main():
    parser = argparse.ArgumentParser(
        description='FLIR A70 열화상 카메라로 작물 온도를 측정합니다.'
    )

    parser.add_argument(
        '-m', '--mode',
        choices=['single', 'auto', 'interactive'],
        default='interactive',
        help='촬영 모드 (기본값: interactive)'
    )

    parser.add_argument(
        '-o', '--output',
        type=str,
        default='./captured_images',
        help='이미지 저장 경로 (기본값: ./captured_images)'
    )

    parser.add_argument(
        '-e', '--emissivity',
        type=float,
        default=0.95,
        help='대상 방사율 (기본값: 0.95, 식물 권장)'
    )

    parser.add_argument(
        '-d', '--distance',
        type=float,
        default=1.0,
        help='측정 거리 (m, 기본값: 1.0)'
    )

    parser.add_argument(
        '-i', '--interval',
        type=float,
        default=60.0,
        help='자동 촬영 간격 (초, 기본값: 60)'
    )

    parser.add_argument(
        '-n', '--count',
        type=int,
        default=None,
        help='자동 촬영 횟수 (기본값: 무제한)'
    )

    parser.add_argument(
        '-p', '--prefix',
        type=str,
        default='crop_thermal',
        help='파일명 접두사 (기본값: crop_thermal)'
    )

    args = parser.parse_args()

    # 캡처 인스턴스 생성
    capture = ThermalCapture(save_path=args.output)

    try:
        # 카메라 설정
        if not capture.setup_camera(
            emissivity=args.emissivity,
            object_distance=args.distance
        ):
            print("카메라 설정 실패. 프로그램을 종료합니다.")
            return 1

        # 모드별 실행
        if args.mode == 'single':
            result = capture.capture_single_image(prefix=args.prefix)
            if result is None:
                return 1

        elif args.mode == 'auto':
            capture.start_auto_capture(
                interval_seconds=args.interval,
                total_count=args.count,
                prefix=args.prefix
            )

        else:  # interactive
            interactive_mode(capture)

        return 0

    except Exception as e:
        print(f"오류 발생: {e}")
        return 1

    finally:
        capture.close()


if __name__ == "__main__":
    exit(main())
