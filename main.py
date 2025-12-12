import logging
import queue
import socket
import struct
import threading
import time
import wave
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

from Crypto.Cipher import AES
from questionary import Choice, checkbox, select

from hex import PacketGen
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

fh = logging.FileHandler('debug.log')
fh.setLevel(logging.DEBUG)

ch = logging.StreamHandler()
ch.setLevel(logging.INFO)

ch.setFormatter(logging.Formatter('[%(name)s]: %(message)s'))
fh.setFormatter(logging.Formatter('%(name)s:%(levelname)s: %(message)s'))

logger.addHandler(ch)  # type: ignore
logger.addHandler(fh)  # type: ignore


class Camera:
    def __init__(self, name: str):
        self.connection_alive = True
        self.name = name
        self.logger = logging.getLogger(f"cams.{name}")

    def generate_magic_key(self, handle_bytes: bytes):
        # pad to 16-bytes
        key = bytearray(handle_bytes.ljust(16, b"\x00")[:16])

        # unsigned long long (8 bytes) (little endian)
        key[4:12] = struct.pack("<Q", MAGIC_1)

        # unsigned int (4 bytes) (little endian)
        key[12:16] = struct.pack("<I", MAGIC_2)

        return bytes(key)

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
                break

    def precompute_payloads(
        self, wav_path: str, cipher: Optional["EcbMode"], encrypt: bool = True
    ) -> tuple[list[bytes], float]:
        """
        Reads WAV, Encodes to ADPCM, Swaps Nibbles, Adds Internal Header, and Encrypts.
        Returns a list of ENCRYPTED PAYLOADS (excluding the transport header).
        """
        self.logger.info("[*] Pre-computing and encrypting audio...")
        payloads: list[bytes] = []

        try:
            wav = wave.open(wav_path, "rb")
        except Exception:
            self.logger.info("Error: input.wav not found")
            return [], 0

        if (
            wav.getframerate() != 8000
            or wav.getsampwidth() != 2
            or wav.getnchannels() != 1
        ):
            raise ValueError("WAV file should be 8khz, 16-bit, Mono.")

        # we want 252 bytes of data, it's in 2-byte format,
        # and there's one extra byte for the predictor
        samples_per_chunk = 252 * 2 + 1

        # 8khz sample rate
        packet_duration = samples_per_chunk / 8000.0
        py_ima = PyIma()
        cycle_count = 0
        start_time = time.time()
        while True:
            raw_bytes = wav.readframes(samples_per_chunk)
            if len(raw_bytes) == 0:
                break

            raw_payload = py_ima.encode_block(raw_bytes)

            encrypted_payload = (
                cipher.encrypt(raw_payload)
                if encrypt and cipher is not None
                else raw_payload
            )
            payloads.append(encrypted_payload)
            cycle_count += 1
        processing_time = time.time() - start_time
        rate = cycle_count / processing_time
        self.logger.info(
            f"[*] Ready. Loaded {len(payloads)} chunks. "
            f"({rate:.2f} chunks per second)"
        )
        return payloads, packet_duration

    def play_audio(
        self,
        cam_info: dict[str, Any],
        audio_file: Path,
        socket_queue: Optional[queue.Queue[socket.socket]],
        loop: bool = True
    ):
        cam_id = cam_info.get("cam_id")
        cam_ip_addr = cam_info.get("ip")
        user = cam_info.get("user")
        passwd = cam_info.get("pass")

        if cam_id is None:
            raise ValueError("One of the cameras is missing 'cam_id'")

        if cam_ip_addr is None:
            raise ValueError("One of the cameras is missing 'ip'")

        if user is None:
            raise ValueError("One of the cameras is missing 'user'")

        if passwd is None:
            raise ValueError("One of the cameras is missing 'pass'")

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
        # From HSLiveDataV2Transmitter::updateAesKey
        encrypt_data = True if version > 30 else False

        self.logger.info(f"Handle: {handle_id_bytes.hex()}")

        aes_key = None
        cipher = None
        if encrypt_data:
            aes_key = self.generate_magic_key(handle_id_bytes)
            self.logger.info(f"AES Key: {aes_key.hex()}")
            cipher = AES.new(  # pyright: ignore[reportUnknownMemberType]
                aes_key, AES.MODE_ECB
            )
        encrypted_chunks, packet_duration = self.precompute_payloads(
            str(audio_file.resolve()), cipher, encrypt=encrypt_data
        )

        if not encrypted_chunks:
            self.logger.info("No audio packets generated.")
            return

        self.logger.info("[2] Connecting to Stream Audio...")
        socket_2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if socket_queue:
            socket_queue.put(socket_2)
        socket_2.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        try:
            socket_2.connect((cam_ip_addr, PORTNUM))
        except Exception as e:
            self.logger.info(f"Stream connect failed: {e}")
            return

        threading.Thread(
            target=self.listen_to_camera, args=(socket_2,), daemon=True
        ).start()

        handshake = packet_gen.get_audio_handshake(handle_id_bytes)
        handshake[8:12] = handle_id_bytes

        self.logger.info("[>] Sending Audio Handshake...")
        socket_2.send(handshake)

        time.sleep(0.5)

        if not self.connection_alive:
            self.logger.info("[!] Camera rejected handshake.")
            return

        self.logger.info(
            f"[TX] Streaming Loop Started ({packet_duration}s per chunk "
            f"/ {(1/packet_duration):.2f} chunks per sec)..."
        )

        start_time = time.time()

        total_packets_sent = 0
        audio_index = 0
        total_chunks = len(encrypted_chunks)

        while self.connection_alive:
            current_payload = encrypted_chunks[audio_index]

            header = packet_gen.get_audio_payload_header(total_packets_sent)

            # 16-byte header + 256-byte data = 272-byte payload
            packet = header + current_payload

            socket_2.send(packet)

            total_packets_sent += 1
            audio_index = (audio_index + 1) % total_chunks
            if audio_index == 0 and not loop:
                self.logger.info("Finished playing")
                socket_2.close()
                break
            target_time = start_time + (total_packets_sent * packet_duration)
            sleep_duration = target_time - time.time()

            if sleep_duration > 0:
                time.sleep(sleep_duration)
            else:
                pass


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


if __name__ == "__main__":
    main()
