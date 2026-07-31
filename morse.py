import io
import math
import wave
import array

MORSE_CODE = {
    'A': '.-',    'B': '-...',  'C': '-.-.',  'D': '-..',   'E': '.',
    'F': '..-.',  'G': '--.',   'H': '....',  'I': '..',    'J': '.---',
    'K': '-.-',   'L': '.-..',  'M': '--',    'N': '-.',    'O': '---',
    'P': '.--.',  'Q': '--.-',  'R': '.-.',   'S': '...',   'T': '-',
    'U': '..-',   'V': '...-',  'W': '.--',   'X': '-..-',  'Y': '-.--',
    'Z': '--..',
    '0': '-----', '1': '.----', '2': '..---', '3': '...--', '4': '....-',
    '5': '.....', '6': '-....', '7': '--...', '8': '---..', '9': '----.',
    '.': '.-.-.-', ',': '--..--', '?': '..--..', "'": '.----.', '!': '-.-.--',
    '/': '-..-.', '(': '-.--.',  ')': '-.--.-', '&': '.-...', ':': '---...',
    ';': '-.-.-.', '=': '-...-', '+': '.-.-.', '-': '-....-', '_': '..--.-',
    '"': '.-..-.', '$': '...-..-', '@': '.--.-.',
}


def text_to_morse_audio(
    text: str,
    wpm: float = 20.0,
    freq: float = 700.0,
    sample_rate: int = 8000,
    volume: float = 0.5,
) -> io.BytesIO:
    """
    Convert a string of text into Morse code audio.

    The output is raw WAV data (mono, 16-bit signed PCM, given sample_rate),
    equivalent to what you'd get from ffmpeg with:
        -ac 1 -ar 8000 -sample_fmt s16

    Args:
        text: The input string to convert (letters, digits, common punctuation).
              Unsupported characters are silently skipped.
        wpm: Speed in words per minute (standard PARIS timing). Default 20.
        freq: Tone frequency in Hz for dots/dashes. Default 700 Hz.
        sample_rate: Output sample rate in Hz. Default 8000 (matches -ar 8000).
        volume: Amplitude scale from 0.0 to 1.0. Default 0.5.

    Returns:
        io.BytesIO containing a complete WAV file, seeked to position 0.
    """
    if not 0.0 < volume <= 1.0:
        raise ValueError("volume must be in (0.0, 1.0]")

    # Standard Morse timing: unit length in seconds derived from PARIS timing.
    # 1 word = 50 units at wpm words/min -> unit = 60 / (50 * wpm) seconds.
    unit = 60.0 / (50.0 * wpm)

    dot_len = unit
    dash_len = 3 * unit
    intra_char_gap = unit       # gap between dots/dashes within a character
    inter_char_gap = 3 * unit   # gap between characters
    inter_word_gap = 15 * unit   # gap between words

    samples = array.array('h')  # signed 16-bit
    max_amp = int(32767 * volume)

    def append_tone(duration_seconds: float):
        n = int(sample_rate * duration_seconds)
        for i in range(n):
            t = i / sample_rate
            val = int(max_amp * math.sin(2 * math.pi * freq * t))
            samples.append(val)

    def append_silence(duration_seconds: float):
        n = int(sample_rate * duration_seconds)
        samples.extend([0] * n)

    words = text.strip().split(' ')
    for w_idx, word in enumerate(words):
        for ch_idx, ch in enumerate(word):
            code = MORSE_CODE.get(ch.upper())
            if code is None:
                continue  # skip unsupported characters
            for sym_idx, symbol in enumerate(code):
                if symbol == '.':
                    append_tone(dot_len)
                else:  # '-'
                    append_tone(dash_len)
                if sym_idx != len(code) - 1:
                    append_silence(intra_char_gap)
            if ch_idx != len(word) - 1:
                append_silence(inter_char_gap)
        if w_idx != len(words) - 1:
            append_silence(inter_word_gap)

    # Silence at end of file
    append_silence(inter_word_gap)

    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as wav_file:
        wav_file.setnchannels(1)          # -ac 1
        wav_file.setsampwidth(2)          # 16-bit -> sample_fmt s16
        wav_file.setframerate(sample_rate)  # -ar 8000
        wav_file.writeframes(samples.tobytes())

    buffer.seek(0)
    return buffer


if __name__ == '__main__':
    # quick self-test
    buf = text_to_morse_audio("SOS Hello World")
    with open('test_morse.wav', 'wb') as f:
        f.write(buf.read())
    print("wrote test_morse.wav, size:", buf.getbuffer().nbytes)