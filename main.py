import argparse
import logging
import queue
import socket
import struct
import threading
import time
import wave
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional, Union

from Crypto.Cipher import AES
from questionary import Choice, checkbox, select

from hex import PacketGen
from mac_ip_resolver import (get_ip_from_mac, get_mac_from_ip, ping_ip,
                             scan_network)
from morse import text_to_morse_audio
from pyima import PyIma
from storage import Storage

if TYPE_CHECKING:
    from Crypto.Cipher._mode_ecb import EcbMode

PORTNUM = 8800

# From libhsMediaLibrary.so -> HSLiveDataV2Transmitter::updateLoginHandle
MAGIC_1 = 0x618123462C14795C
MAGIC_2 = 0x82800DF0

logger = logging.getLogger("cams")
logger.setLevel(logging.DEBUG)

fh = logging.FileHandler("debug.log")
fh.setLevel(logging.DEBUG)

ch = logging.StreamHandler()
ch.setLevel(logging.INFO)

ch.setFormatter(logging.Formatter("[%(name)s]: %(message)s"))
fh.setFormatter(logging.Formatter("%(name)s:%(levelname)s: %(message)s"))

logger.addHandler(ch)  # type: ignore
logger.addHandler(fh)  # type: ignore

yaml_lock = threading.Lock()
active_cameras = {}


class Camera:
    def __init__(self, name: str):
        self.connection_alive = True
        self.name = name
        self.logger = logging.getLogger(f"cams.{name}")
        self.packet_queue: queue.Queue[Optional[bytes]] = queue.Queue(maxsize=200)

    def generate_magic_key(self, handle_bytes: bytes):
        # pad to 16-bytes
        key = bytearray(handle_bytes.ljust(16, b"\x00")[:16])

        # unsigned long long (8 bytes) (little endian)
        key[4:12] = struct.pack("<Q", MAGIC_1)

        # unsigned int (4 bytes) (little endian)
        key[12:16] = struct.pack("<I", MAGIC_2)

        return bytes(key)

    def stop(self):
        self.connection_alive = False
        try:
            self.packet_queue.put_nowait(None)
        except queue.Full:
            pass

    def _receive_socket(self, sock: socket.socket):
        data = sock.recv(1024)
        self.logger.debug("RECEIVED: " + data.hex())
        return data

    def listen_to_camera(self, sock: socket.socket):
        "Continuously receive data from socket until server closes connection"

        while self.connection_alive:
            try:
                data = self._receive_socket(sock)
                if not data:
                    self.logger.info("\n[!] Connection closed by camera.")
                    self.connection_alive = False
                    break
            except Exception:
                self.connection_alive = False
                break

    def _producer_thread(
        self, wav_path: str, cipher: Optional["EcbMode"], encrypt: bool, loop: bool
    ):
        """
        Producer Thread: Reads WAV, encodes, encrypts, and puts payloads on the queue.
        """
        self.logger.info("[*] Producer thread started.")
        try:
            with wave.open(wav_path, "rb") as wav:
                if not (
                    wav.getframerate() == 8000
                    and wav.getsampwidth() == 2
                    and wav.getnchannels() == 1
                ):
                    raise ValueError("WAV file must be 8khz, 16-bit, Mono.")

                samples_per_chunk = 252 * 2 + 1
                py_ima = PyIma()

                while self.connection_alive:
                    raw_bytes = wav.readframes(samples_per_chunk)
                    if len(raw_bytes) == 0:
                        if not loop:
                            self.logger.info("End of file. Producer stopping.")
                            self.packet_queue.put(None)
                            break
                        self.logger.info("Audio source looping...")
                        wav.rewind()
                        py_ima.reset_state()
                        continue

                    raw_payload = py_ima.encode_block(raw_bytes)

                    encrypted_payload = (
                        cipher.encrypt(raw_payload)
                        if encrypt and cipher
                        else raw_payload
                    )

                    self.packet_queue.put(encrypted_payload)

        except Exception as e:
            self.logger.error(f"Producer thread failed: {e}")
            self.packet_queue.put(None)

    def _consumer_thread(
        self, sock: socket.socket, packet_gen: PacketGen, packet_duration: float
    ):
        """
        Consumer Thread: Pulls pre-made payloads from the queue and sends them.
        """
        self.logger.info("[*] Consumer thread started. Streaming...")
        start_time = time.time()
        total_packets_sent = 0

        try:
            while self.connection_alive:
                encrypted_payload = self.packet_queue.get(timeout=10)

                if encrypted_payload is None:
                    self.logger.info("Consumer received stop signal from producer.")
                    break

                header = packet_gen.get_audio_payload_header(total_packets_sent)
                packet = header + encrypted_payload

                sock.sendall(packet)

                total_packets_sent += 1

                target_time = start_time + (total_packets_sent * packet_duration)
                sleep_duration = target_time - time.time()
                if sleep_duration > 0:
                    time.sleep(sleep_duration)

        except queue.Empty:
            self.logger.warning(
                "[!] Consumer timed out: Producer is not generating packets."
            )
        except Exception as e:
            self.logger.error(f"[!] Consumer thread error: {e}")
        finally:
            self.connection_alive = False

    def _resolve_and_update_ip(
        self, cam_ip_addr: Optional[str], saved_mac_addr: str, cam_info: dict[str, Any]
    ) -> Optional[str]:
        subnet = (
            f"{'.'.join(cam_ip_addr.split('.')[:3])}.0/24"
            if cam_ip_addr
            else "192.168.1.0/24"
        )
        scan_network(subnet)
        new_ip_addr = get_ip_from_mac(saved_mac_addr)
        if new_ip_addr:
            self.logger.info(f"{cam_ip_addr} -> {new_ip_addr}")
            cam_info["ip"] = new_ip_addr
            with yaml_lock:
                st = Storage()
                data = st.load()
                if self.name in data:
                    data[self.name]["ip"] = new_ip_addr
                    st.save(data)
            return new_ip_addr
        return None

    def play_audio(
        self,
        cam_info: dict[str, Any],
        audio_file: Union[Path, BytesIO],
        socket_queue: Optional[queue.Queue[socket.socket]],
        loop: bool = True,
    ):
        cam_id = cam_info.get("cam_id")
        cam_ip_addr = cam_info.get("ip")
        saved_mac_addr = cam_info.get("mac")
        user = cam_info.get("user")
        passwd = cam_info.get("pass")

        if cam_id is None:
            raise ValueError("One of the cameras is missing 'cam_id'")

        if cam_ip_addr is None and saved_mac_addr is None:
            raise ValueError(
                "One of the cameras is missing 'ip' and 'mac'. You need at least one."
            )

        if user is None:
            raise ValueError("One of the cameras is missing 'user'")

        if passwd is None:
            raise ValueError("One of the cameras is missing 'pass'")

        is_online = False
        if cam_ip_addr:
            self.logger.info(f"Pinging {cam_ip_addr}...")
            is_online = ping_ip(cam_ip_addr)

        if is_online:
            if saved_mac_addr:
                curr_mac_addr = get_mac_from_ip(cam_ip_addr)
                if curr_mac_addr != saved_mac_addr:
                    self.logger.info(f"[!] MAC address of cam {self.name} has changed.")
                    cam_ip_addr = self._resolve_and_update_ip(
                        cam_ip_addr, saved_mac_addr, cam_info
                    )
                    if not cam_ip_addr:
                        self.logger.info(
                            f"Could not resolve new IP for {saved_mac_addr}."
                        )
                        return
        else:
            if saved_mac_addr:
                self.logger.info(
                    f"[!] Camera {self.name} is offline. Scanning for MAC..."
                )
                cam_ip_addr = self._resolve_and_update_ip(
                    cam_ip_addr, saved_mac_addr, cam_info
                )
                if not cam_ip_addr:
                    self.logger.info(
                        f"[!] Camera {self.name} is offline and could not be found via MAC."
                    )
                    return
            else:
                self.logger.info(
                    f"[!] Camera {self.name} is offline and has no MAC address saved."
                )
                return

        packet_gen = PacketGen(cam_id, user, passwd)

        self.logger.info("[1] Connecting to fetch Handle...")
        socket_1 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if socket_queue:
            socket_queue.put(socket_1)
        try:
            socket_1.connect((cam_ip_addr, PORTNUM))
            socket_1.send(packet_gen.get_login())
            response = self._receive_socket(socket_1)
            socket_1.close()
        except Exception as e:
            self.logger.info(f"Error connecting: {e}")
            return

        if not response.startswith(b"\x90\x04"):
            self.logger.info(f"Error: Expected 90 04, got {response.hex()[:10]}")
            return

        handle_id_bytes = response[13:17]
        version = response[12]
        self.logger.info(f"CAMERA VERSION: {version}")
        encrypt_data = True if version > 30 else False
        self.logger.info(f"Handle: {handle_id_bytes.hex()}")

        cipher = None
        if encrypt_data:
            aes_key = self.generate_magic_key(handle_id_bytes)
            self.logger.info(f"AES Key: {aes_key.hex()}")
            cipher = AES.new(  # pyright: ignore[reportUnknownMemberType]
                aes_key, AES.MODE_ECB
            )

        audio_input = str(audio_file.resolve()) if isinstance(audio_file, Path) else audio_file
        producer_thread = threading.Thread(
            target=self._producer_thread,
            args=(audio_input, cipher, encrypt_data, loop),
            daemon=True,
        )
        producer_thread.start()

        self.logger.info("[2] Connecting to Stream Audio...")
        socket_2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if socket_queue:
            socket_queue.put(socket_2)
        socket_2.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        try:
            socket_2.connect((cam_ip_addr, PORTNUM))
        except Exception as e:
            self.logger.info(f"Stream connect failed: {e}")
            self.connection_alive = False
            return

        threading.Thread(
            target=self.listen_to_camera, args=(socket_2,), daemon=True
        ).start()

        handshake = packet_gen.get_audio_handshake(handle_id_bytes)
        self.logger.info("[>] Sending Audio Handshake...")
        socket_2.send(handshake)
        time.sleep(0.5)

        if not self.connection_alive:
            self.logger.info("[!] Camera rejected handshake.")
            return

        packet_duration = (252 * 2 + 1) / 8000.0
        consumer_thread = threading.Thread(
            target=self._consumer_thread,
            args=(socket_2, packet_gen, packet_duration),
            daemon=True,
        )
        consumer_thread.start()

        try:
            producer_thread.join()
            consumer_thread.join()
        except KeyboardInterrupt:
            self.logger.info("\nStopping stream...")
        finally:
            self.connection_alive = False
            if not getattr(socket_2, "_closed", False):
                socket_2.close()
            self.logger.info(f"Stream for {self.name} stopped.")


def thread_wrapper(
    target_func: Callable[[Any], None],
    args: tuple[Any],
    err_queue: queue.Queue[Exception],
    cam_name: str,
):
    try:
        target_func(*args)
    except Exception as e:
        e.camera_name = cam_name  # pyright: ignore[reportAttributeAccessIssue]
        err_queue.put(e)


def main():
    parser = argparse.ArgumentParser(description="V380 Camera Audio Player")
    parser.add_argument(
        "-s", "--server", action="store_true", help="Run as FastAPI server"
    )
    args = parser.parse_args()

    if args.server:
        import uvicorn

        uvicorn.run(app, host="0.0.0.0", port=8169)
        return

    storage = Storage()
    cams = storage.load()
    if cams is None:
        print("data.yaml is empty. Please fill it up first.")
        return
    choices: Optional[list[str]] = checkbox("Select a camera:", choices=cams).ask()
    if not choices:
        return

    audio_folder = Path("audio")
    audio_folder.mkdir(exist_ok=True)
    files = [Choice(x.name, x) for x in audio_folder.glob("*.wav")]
    input_wav: Optional[Path] = select("Select an audio file:", files).ask()
    if input_wav is None:
        return
    error_queue: queue.Queue[Exception] = queue.Queue()
    socket_queue: queue.Queue["socket.socket"] = queue.Queue()
    threads: list[threading.Thread] = []

    print(f"Streams started on {len(choices)} cameras. Press Ctrl+C to stop.")

    for cam_name in choices:
        cam_obj = Camera(cam_name)
        url = cams.get(cam_name)

        t = threading.Thread(
            target=thread_wrapper,
            args=(
                cam_obj.play_audio,
                (url, input_wav, socket_queue),
                error_queue,
                cam_name,
            ),
        )

        t.daemon = True
        t.start()
        threads.append(t)

    try:
        while True:
            if not any(t.is_alive() for t in threads) and error_queue.empty():
                print("All audio streams finished.")
                break

            try:
                exc = error_queue.get_nowait()

                name = getattr(exc, "camera_name", "Unknown")
                print(f"Error on camera '{name}': {exc}")

                raise exc
            except queue.Empty:
                pass

            time.sleep(0.5)

    except KeyboardInterrupt:
        print("\nStopping...")
        socket_closed = 0
        while not socket_queue.empty():
            socket = socket_queue.get()
            if not getattr(socket, "_closed", False):
                socket.close()
                socket_closed += 1
        print(f"{socket_closed} sockets closed!")


from fastapi import FastAPI, HTTPException

app = FastAPI()


@app.api_route("/play", methods=["GET", "POST"])
def play_audio_api(camera: str, audio: Optional[str] = None, tts: Optional[str] = None):
    storage = Storage()
    cams = storage.load()
    if not cams:
        raise HTTPException(status_code=400, detail="data.yaml is empty")

    if audio:
        audio_path = Path("audio") / audio
        if not audio_path.exists() and tts is None:
            raise HTTPException(status_code=404, detail="Audio file not found, TTS message also missing")        
    if tts:
        audio_path = text_to_morse_audio(tts)

    cam_names = [c.strip() for c in camera.split(",")]
    started = []

    for cam_name in cam_names:
        if cam_name not in cams:
            continue

        if cam_name in active_cameras:
            active_cameras[cam_name].stop()

        cam_info = cams[cam_name]
        cam_obj = Camera(cam_name)
        active_cameras[cam_name] = cam_obj

        t = threading.Thread(
            target=cam_obj.play_audio, args=(cam_info, audio_path, None), daemon=True
        )
        t.start()
        started.append(cam_name)

    return {"status": "started", "cameras": started}


@app.api_route("/stop", methods=["GET", "POST"])
def stop_audio_api(camera: str):
    cam_names = [c.strip() for c in camera.split(",")]
    stopped = []
    for cam_name in cam_names:
        if cam_name in active_cameras:
            active_cameras[cam_name].stop()
            del active_cameras[cam_name]
            stopped.append(cam_name)
    return {"status": "stopped", "cameras": stopped}


@app.get("/list")
def list_cameras_api():
    storage = Storage()
    cams = storage.load() or {}

    result = {}
    for cam_name in cams:
        is_playing = False
        if cam_name in active_cameras:
            if active_cameras[cam_name].connection_alive:
                is_playing = True
            else:
                del active_cameras[cam_name]

        result[cam_name] = {"playing": is_playing}

    return result


if __name__ == "__main__":
    main()
