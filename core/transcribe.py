"""Voice check-ins with Nemotron ASR.

NVIDIA hosts `nvidia/nemotron-asr-streaming` behind Riva's gRPC API (not the
OpenAI /audio/transcriptions route), and it only supports *streaming*
recognition. So we:
  1. read the browser's WAV recording, mix it down to 16-bit mono PCM,
  2. stream it in small chunks to grpc.nvcf.nvidia.com:443 with the model's
     function-id + our API key,
  3. join the final transcripts.

Settings (.env / Streamlit secrets):
  PIP_ASR_MODEL        model name (just a label for the UI), e.g. nvidia/nemotron-asr-streaming
  PIP_ASR_FUNCTION_ID  the function-id from the model's API page on build.nvidia.com
                       (defaults to the hosted nemotron-asr-streaming one)
  PIP_ASR_URI          defaults to grpc.nvcf.nvidia.com:443
If gRPC isn't available we fall back to the OpenAI-style endpoint, for
self-hosted / proxy setups that expose one.
"""
import array
import io
import time
import wave
from pathlib import Path

from . import config
from .nemotron import Nemotron

TEST_CLIP = Path(__file__).resolve().parent.parent / "assets" / "asr_test.wav"
TEST_WORDS = "hi pip i keep putting off my lab report"


class ASRError(Exception):
    pass


def _pcm_mono16(audio_bytes: bytes) -> tuple[bytes, int]:
    """WAV bytes -> (16-bit mono little-endian PCM, sample rate)."""
    try:
        with wave.open(io.BytesIO(audio_bytes)) as w:
            ch, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            raw = w.readframes(w.getnframes())
    except (wave.Error, EOFError) as e:
        raise ASRError(f"couldn't read the recording as WAV ({e})") from e
    if width != 2:
        if width == 1:  # unsigned 8-bit -> signed 16-bit
            raw = array.array("h", ((b - 128) << 8 for b in raw)).tobytes()
        elif width == 4:  # 32-bit -> keep the top 16 bits
            a = array.array("i", raw)
            raw = array.array("h", (x >> 16 for x in a)).tobytes()
        else:
            raise ASRError(f"unsupported sample width: {width * 8}-bit")
    if ch > 1:  # average the channels
        s = array.array("h", raw)
        raw = array.array("h", (sum(s[i:i + ch]) // ch for i in range(0, len(s) - ch + 1, ch))).tobytes()
    return raw, rate


def _riva(pcm: bytes, rate: int, api_key: str) -> str:
    import riva.client  # nvidia-riva-client

    auth = riva.client.Auth(uri=config.ASR_URI, use_ssl=True, metadata_args=[
        ["function-id", config.ASR_FUNCTION_ID], ["authorization", f"Bearer {api_key}"]])
    asr = riva.client.ASRService(auth)
    rc = riva.client.RecognitionConfig(
        encoding=riva.client.AudioEncoding.LINEAR_PCM, sample_rate_hertz=rate, audio_channel_count=1,
        language_code="en-US", max_alternatives=1, enable_automatic_punctuation=True)
    sc = riva.client.StreamingRecognitionConfig(config=rc, interim_results=False)
    step = max(rate // 10, 1) * 2  # ~100 ms of audio per chunk
    chunks = (pcm[i:i + step] for i in range(0, len(pcm), step))
    out = []
    for resp in asr.streaming_response_generator(audio_chunks=chunks, streaming_config=sc):
        for res in resp.results:
            if res.is_final and res.alternatives:
                out.append(res.alternatives[0].transcript.strip())
    return " ".join(t for t in out if t).strip()


def _openai(client: Nemotron, audio_bytes: bytes) -> str:
    f = io.BytesIO(audio_bytes)
    f.name = "checkin.wav"
    r = client._client.audio.transcriptions.create(model=config.ASR_MODEL, file=f)
    return (getattr(r, "text", None) or "").strip()


def transcribe_or_raise(client: Nemotron, audio_bytes: bytes) -> str:
    if client.demo:
        raise ASRError("no NVIDIA_API_KEY set")
    if not config.ASR_MODEL:
        raise ASRError("PIP_ASR_MODEL isn't set")
    pcm, rate = _pcm_mono16(audio_bytes)
    try:
        import riva.client  # noqa: F401
    except ImportError:
        try:
            return _openai(client, audio_bytes)
        except Exception as e:
            raise ASRError("nvidia-riva-client isn't installed (pip install -r requirements.txt), "
                           f"and the OpenAI-style endpoint failed too: {str(e)[:160]}") from e
    try:
        return _riva(pcm, rate, client.api_key)
    except Exception as e:
        msg = str(getattr(e, "details", lambda: "")() or e)
        hint = ""
        low = msg.lower()
        if "unauth" in low or "401" in low or "permission" in low or "403" in low:
            hint = " (API key not allowed for this model)"
        elif "function" in low and ("not found" in low or "invalid" in low):
            hint = " (check PIP_ASR_FUNCTION_ID on the model's API page)"
        raise ASRError(f"{msg[:220]}{hint}") from e


def transcribe(client: Nemotron, audio_bytes: bytes) -> str | None:
    """Best effort: the transcript, or None if voice isn't set up / failed."""
    try:
        return transcribe_or_raise(client, audio_bytes) or None
    except ASRError:
        return None


def self_test(client: Nemotron) -> tuple[bool, str]:
    """Transcribe the bundled clip ('Hi Pip. I keep putting off my lab report.') and score it."""
    if not TEST_CLIP.exists():
        return False, "assets/asr_test.wav is missing"
    t0 = time.time()
    try:
        text = transcribe_or_raise(client, TEST_CLIP.read_bytes())
    except ASRError as e:
        return False, str(e)
    secs = time.time() - t0
    if not text:
        return False, f"connected, but got an empty transcript ({secs:.1f}s)"
    want = set(TEST_WORDS.split())
    got = {w.strip(".,!?'\"").lower() for w in text.split()}
    score = len(want & got) / len(want)
    return score >= 0.6, f'heard "{text}" · {score:.0%} of words right · {secs:.1f}s'
